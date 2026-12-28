#!/usr/bin/env python3
"""forgenode service definitions (WF-008B T4): plan §7 (every key of every definition, both platforms), §6 (the exit-code
mapping in every definition: B4, B5), N5 (setgid IPC dir), AC-10 (no network, egress or capability key), staging ==
production bytes, refusal of values that could inject a directive, `parse` round trips; `plutil -lint` on darwin and
`systemd-analyze verify` where present (otherwise reported SKIPPED, never a pass)."""
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import layout as L  # noqa: E402
from forgenode import services as S  # noqa: E402

C = T.Checker("forgenode-services")
ROOT = T.make_tmp()
PYV, LIMAV = "3.13.18+20261208", "2.3.0"
REL = T.RELEASE_ID


def render(platform, root="", cfg=None, pyv=PYV, limav=LIMAV):
    return S.render(L.Layout(platform, root=root), cfg if cfg is not None else T.sample_config(platform),
                    python_version=pyv, lima_version=limav)


mac, lin = L.Layout("darwin"), L.Layout("linux")
dm, dl = render("darwin"), render("linux")

# ── keys: exactly the layout's definitions ──────────────────────────────────────────────────────────────
C.check("darwin keys are the layout's paths", sorted(dm), sorted(mac.service_definitions.values()))
C.check("linux keys are the layout's paths", sorted(dl), sorted(lin.service_definitions.values()))
C.true("every value is bytes", all(isinstance(v, bytes) for v in list(dm.values()) + list(dl.values())))

# ── macOS goldens (every key: dict equality leaves no room for an extra one) ─────────────────────────
NODE_PLIST = mac.service_definitions["node_plist"]
LIMA_PLIST = mac.service_definitions["lima_plist"]
node = plistlib.loads(dm[NODE_PLIST])
C.check("node plist: every key", node, {
    "Label": "dev.wellforge.node",
    "ProgramArguments": ["/Library/WellForge/python/%s/bin/python3.13" % PYV, "-I", "-S", "-B",
                         "/Library/WellForge/releases/%s/wellforge/forge-node.py" % REL, "bootstrap",
                         "--config", "/Library/WellForge/etc/deployment.json"],
    "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30, "Umask": 63,
    "StandardOutPath": "/Library/Logs/WellForge/bootstrap.log",
    "StandardErrorPath": "/Library/Logs/WellForge/bootstrap.log",
    "ProcessType": "Standard"})
C.true("node plist: no EnvironmentVariables (root job starts from launchd's environment)", "EnvironmentVariables" not in node)
C.true("node plist: no UserName (the bootstrap drops privileges itself)", "UserName" not in node and "GroupName" not in node)
C.check("node plist argv uses layout (B6 stable interpreter, entry script)", node["ProgramArguments"][:5],
        [mac.python(PYV), "-I", "-S", "-B", mac.entry_script(REL)])
lima = plistlib.loads(dm[LIMA_PLIST])
C.check("lima plist: every key (A18: the root launcher, no UserName/GroupName/InitGroups/environment)", lima, {
    "Label": "dev.wellforge.lima",
    "ProgramArguments": ["/Library/WellForge/python/%s/bin/python3.13" % PYV, "-I", "-S", "-B",
                         "/Library/WellForge/releases/%s/wellforge/forge-node.py" % REL, "lima-launch",
                         "--config", "/Library/WellForge/etc/deployment.json"],
    "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30, "Umask": 63,
    "StandardOutPath": "/Library/Logs/WellForge/lima-launch.log",
    "StandardErrorPath": "/Library/Logs/WellForge/lima-launch.log",
    "ProcessType": "Standard"})
C.true("lima plist: launchd does no identity change (the launcher's verified drop does, A16/A18)",
       not {"UserName", "GroupName", "InitGroups", "EnvironmentVariables"} & set(lima))
C.true("lima plist: launchd's descriptors go to the root-only launch log, never a service-owned path",
       lima["StandardOutPath"] == mac.lima_launch_log and lima["StandardErrorPath"] == mac.lima_launch_log
       and not lima["StandardOutPath"].startswith(mac.data_root))
C.true("lima plist: no limactl, no Homebrew path in the definition (the launcher takes limactl from the release record)",
       "limactl" not in dm[LIMA_PLIST].decode() and "homebrew" not in dm[LIMA_PLIST].decode().lower())
# Byte pins: plistlib output must not drift between Pythons (3.9 and 3.13 measured identical).
C.check("node plist bytes pinned", hashlib.sha256(dm[NODE_PLIST]).hexdigest()[:16], "473797a6ab13c9a1")
# A18: the pre-A18 definition (b610c251..., the one the window host ran) started limactl under launchd's UserName with
# InitGroups=false - no setgroups(), so the credential kept the directory groups [12, 61, 100, 309, 701] (observed).
C.check("lima plist bytes pinned (A18; the pre-A18 b610c251... ran limactl directly as UserName)",
        hashlib.sha256(dm[LIMA_PLIST]).hexdigest()[:16], "2a4383792710aa07")

# ── Linux goldens (byte-exact) ──────────────────────────────────────────────────────────────────────────
HDR = "# Managed by forge-node (WF-008B). Do not edit: `forge-node verify` byte-compares this file.\n"
NODE_UNIT = HDR + """
[Unit]
Description=WellForge node service (WF-008B)
Requires=user@401.service
After=user@401.service
Requires=wellforge-egress-guard.service
After=wellforge-egress-guard.service

[Service]
Type=simple
User=wellforge
Group=wellforge
SupplementaryGroups=
UMask=0077
ExecStart=/opt/wellforge/python/%s/bin/python3.13 -I -S -B /opt/wellforge/releases/%s/wellforge/forge-node.py service --config /etc/wellforge/deployment.json
LoadCredentialEncrypted=wellforge:/etc/wellforge/credentials
Restart=on-failure
RestartSec=30
RestartPreventExitStatus=3 243
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/wellforge /run/wellforge
PrivateTmp=yes
RestrictSUIDSGID=yes
LockPersonality=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
ProtectHome=read-only
PrivateDevices=yes
CapabilityBoundingSet=
AmbientCapabilities=
RestrictNamespaces=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallErrorNumber=EPERM
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectClock=yes
ProtectHostname=yes
RestrictRealtime=yes

[Install]
WantedBy=multi-user.target
""" % (PYV, REL)
DOCKER_UNIT = HDR + """
[Unit]
Description=WellForge rootless Docker daemon (WF-008B)
ConditionUser=wellforge

[Service]
Type=notify
NotifyAccess=all
Delegate=yes
KillMode=mixed
Environment=PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
Environment=HOME=%h
Environment=XDG_RUNTIME_DIR=%t
Environment=XDG_CONFIG_HOME=%h/.config
Environment=XDG_DATA_HOME=%h/.local/share
ExecStart=/usr/bin/dockerd-rootless.sh --config-file=/etc/wellforge/docker-daemon.json
ExecStartPost=/usr/bin/chmod 0600 %t/docker.sock
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
"""
TMPFILES = HDR + "d /run/wellforge 2750 wellforge wellforge-ops -\n"
U_NODE, U_DOCKER, U_TMP = (lin.service_definitions[k] for k in ("node_unit", "docker_user_unit", "tmpfiles"))
C.check("node unit golden", dl[U_NODE].decode(), NODE_UNIT)
C.check("docker user unit golden", dl[U_DOCKER].decode(), DOCKER_UNIT)
C.check("tmpfiles golden (setgid 2750 svc:ops, N5)", dl[U_TMP].decode(), TMPFILES)
# WF-008C amendment (image store): dockerd reads ONLY the root-owned classic-store configuration. Negative control: at
# 926cf07 the unit's ExecStart is the bare dockerd-rootless.sh (the service identity's own daemon.json, or none, decides the
# image store) and these checks fail.
from forgenode import imagestore as IS  # noqa: E402
_dx = S.parse(U_DOCKER, dl[U_DOCKER])["Service"]["ExecStart"]
C.check("image store: the rootless unit passes exactly the root-owned config file to dockerd",
        _dx, ["/usr/bin/dockerd-rootless.sh --config-file=" + lin.docker_daemon_config])
C.check("image store: the config file lives in the protected etc directory", lin.docker_daemon_config,
        "/etc/wellforge/docker-daemon.json")
C.check("image store: a staging render names the PRODUCTION config path (content is root-independent)",
        S.parse(U_DOCKER, render("linux", root=ROOT + "/stg-is")[L.Layout("linux", root=ROOT + "/stg-is").service_definitions[
            "docker_user_unit"]])["Service"]["ExecStart"], _dx)
C.check("image store: the daemon configuration is the documented key plus an explicit classic driver",
        json.loads(IS.daemon_config_bytes()), {"features": {"containerd-snapshotter": False}, "storage-driver": "overlay2"})
C.check("image store: the configuration bytes are canonical (sorted, indented, one trailing newline)",
        IS.daemon_config_bytes(), b'{\n  "features": {\n    "containerd-snapshotter": false\n  },\n  "storage-driver": "overlay2"\n}\n')
C.check("image store: macOS has no node dockerd configuration (the Lima guest's daemon is untouched)",
        L.Layout("darwin").docker_daemon_config, None)
C.true("image store: no macOS definition names the config file or --config-file",
       not any(b"docker-daemon.json" in v or b"--config-file" in v for v in render("darwin").values()))
C.check("unit paths", (U_NODE, U_DOCKER, U_TMP), ("/etc/systemd/system/wellforge-node.service",
                                                 "/etc/systemd/user/wellforge-docker.service", "/etc/tmpfiles.d/wellforge.conf"))

# Linux: no bootstrap and no --credentials-fd. WF-008C: ONE LoadCredentialEncrypted for the whole credentials directory,
# whatever the number of slots, never one per slot: a per-slot line makes systemd fail the unit (exit 243) as soon as one
# slot is not stored, so `credential remove` + restart took the whole node down (negative control: at dda62c7 this renders
# one `NAME:<dir>/NAME.cred` line per slot and both checks below fail).
two = T.sample_config("linux", credentials=[{"name": "ANTHROPIC_API_KEY", "purpose": "harness:claude-code"},
                                            {"name": "OPENAI_API_KEY", "purpose": "harness:codex"}])
u2 = S.parse(U_NODE, render("linux", cfg=two)[U_NODE])
C.check("one directory LoadCredentialEncrypted for every slot", u2["Service"]["LoadCredentialEncrypted"],
        ["wellforge:" + lin.credentials_dir])
C.true("no per-slot credential file is named in the unit (a missing slot never fails the unit)",
       not any(lin.credential_file(n).encode() in render("linux", cfg=two)[U_NODE] for n in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")))
u0 = S.parse(U_NODE, render("linux", cfg=T.sample_config("linux", credentials=[]))[U_NODE])
C.true("no slot, no LoadCredentialEncrypted", "LoadCredentialEncrypted" not in u0["Service"])
C.true("linux ExecStart is service mode, never bootstrap/--credentials-fd",
       " service --config " in NODE_UNIT and "bootstrap" not in NODE_UNIT and "credentials-fd" not in NODE_UNIT)
C.check("Requires/After name the service uid's user manager (§7.64: Requires, not Wants) and the egress guard "
        "(WF-008C D1 amendment)",
        S.parse(U_NODE, dl[U_NODE])["Unit"], {"Description": ["WellForge node service (WF-008B)"],
                                             "After": ["user@401.service", "wellforge-egress-guard.service"],
                                             "Requires": ["user@401.service", "wellforge-egress-guard.service"]})
C.true("§7.64: the node unit no longer only Wants the user manager", b"Wants=" not in dl[U_NODE])

# ── WF-008C D1 amendment (2026-12-22): the guest-local egress guard's three units ────────────────────────────────────
U_GUARD = lin.service_definitions["egress_guard_unit"]
U_GCHECK = lin.service_definitions["egress_guard_check_unit"]
U_GTIMER = lin.service_definitions["egress_guard_timer"]
GEXEC = S.parse(U_NODE, dl[U_NODE])["Service"]["ExecStart"][0].replace(" service --config /etc/wellforge/deployment.json",
                                                                 " egress-guard %s")
g = S.parse(U_GUARD, dl[U_GUARD])
C.check("guard unit: root oneshot, kept active, ordered before the user manager and the node, required by the user manager",
        (g["Unit"], g["Service"], g["Install"]),
        ({"Description": ["WellForge egress guard (WF-008C)"], "After": ["systemd-resolved.service"],
          "Before": ["user@401.service wellforge-node.service"]},
         {"Type": ["oneshot"], "RemainAfterExit": ["yes"], "UMask": ["0022"],
          "RuntimeDirectory": ["wellforge-egress-guard"], "RuntimeDirectoryMode": ["0755"],
          "ExecStart": [GEXEC % "apply"], "NoNewPrivileges": ["yes"]},
         {"WantedBy": ["multi-user.target"], "RequiredBy": ["user@401.service"]}))
C.true("guard unit: no User= (root), no ExecStop (stopping never unloads the table)",
       "User" not in g["Service"] and "ExecStop" not in g["Service"])
gc = S.parse(U_GCHECK, dl[U_GCHECK])
C.check("guard check unit: root oneshot, runs `egress-guard check` only while the guard is active (Requisite: a tick never "
        "stops a guard restart, QE B2), no install section (the timer starts it)",
        gc, {"Unit": {"Description": ["WellForge egress guard check (WF-008C)"], "Requisite": ["wellforge-egress-guard.service"],
                      "After": ["wellforge-egress-guard.service"]},
             "Service": {"Type": ["oneshot"], "UMask": ["0022"], "ExecStart": [GEXEC % "check"], "NoNewPrivileges": ["yes"]}})
gt = S.parse(U_GTIMER, dl[U_GTIMER])
C.check("guard timer: every 5 s from activation, 1 s accuracy, starts the check unit",
        gt["Timer"], {"OnActiveSec": ["5s"], "OnUnitActiveSec": ["5s"], "AccuracySec": ["1s"],
                      "Unit": ["wellforge-egress-guard-check.service"]})

# ── §6 exit-code mapping in every definition ────────────────────────────────────────────────────────────
for path in (NODE_PLIST, LIMA_PLIST):
    p = plistlib.loads(dm[path])
    C.check("%s: restart on non-zero only, throttled" % os.path.basename(path),
            (p["KeepAlive"], p["ThrottleInterval"]), ({"SuccessfulExit": False}, L.RESTART_THROTTLE_S))
for path in (U_NODE, U_DOCKER):
    s = S.parse(path, dl[path])["Service"]
    C.check("%s: on-failure, RestartSec=%d" % (os.path.basename(path), L.RESTART_THROTTLE_S),
            (s["Restart"], s["RestartSec"]), (["on-failure"], [str(L.RESTART_THROTTLE_S)]))
C.check("node unit: 3 and 243 are not restarted (B4/B5)",
        S.parse(U_NODE, dl[U_NODE])["Service"]["RestartPreventExitStatus"], ["%d 243" % L.EXIT_FIRST_STAGE])

# ── AC-10: no network, egress, socket or capability key anywhere ────────────────────────────────────────
FORBIDDEN = ("Sockets", "MachServices", "inetdCompatibility", "AmbientCapabilities", "CapabilityBoundingSet",
             "IPAddress", "PrivateNetwork", "RestrictAddressFamilies", "SocketBind", "ListenStream", "network",
             "egress", "Network", "Privileged", "LimitLoadToSessionType", "SessionCreate", "DYLD_", "LD_", "PYTHON")
# WF-008C S-3, a deliberate and exact amendment: three of these keys may appear ONLY as the restriction itself, whole
# line equal: an empty capability bounding set, an empty ambient set, and the address-family allowlist of the node unit.
# Any other value (a capability, the `~` deny-list form, another family) is still a forbidden key.
RESTRICTING_LINES = {"CapabilityBoundingSet=", "AmbientCapabilities=", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6"}
# WF-008C D1 amendment (2026-12-22), equally exact: the node unit may name the guest-local egress guard ONLY as these two
# dependency lines, and the guard's own three units may carry ONLY these lines that name it (whole line equal). Every other
# line of every definition is still scanned, so a network key, or `egress` anywhere else, is still refused.
GUARD_LINES = {"Requires=wellforge-egress-guard.service", "After=wellforge-egress-guard.service",
               "Requisite=wellforge-egress-guard.service",
               "Description=WellForge egress guard (WF-008C)", "Description=WellForge egress guard check (WF-008C)",
               "Description=WellForge egress guard check timer (WF-008C)", "RuntimeDirectory=wellforge-egress-guard",
               "Unit=wellforge-egress-guard-check.service"}
GUARD_EXEC = re.compile(r"ExecStart=/opt/wellforge/python/[^ /]+/bin/python3\.13 -I -S -B "
                        r"/opt/wellforge/releases/[^ /]+/wellforge/forge-node\.py egress-guard (apply|check)\Z")


def forbidden_in(text):
    rest = "\n".join(line for line in text.splitlines()
                     if line not in RESTRICTING_LINES and line not in GUARD_LINES and not GUARD_EXEC.match(line))
    return [f for f in FORBIDDEN if f in rest]


for desc, line in (("an egress-named network key", "IPAddressDeny=any"),
                   ("egress in another directive", "Environment=WF_egress=1"),
                   ("the guard name in a Wants (not an admitted line)", "Wants=wellforge-egress-guard.service"),
                   ("another egress unit required", "Requires=wellforge-egress-guard2.service"),
                   ("the guard command with an extra argument", "ExecStart=/opt/wellforge/python/v/bin/python3.13 -I -S "
                    "-B /opt/wellforge/releases/r/wellforge/forge-node.py egress-guard apply --network"),
                   ("a network key beside the guard lines", "PrivateNetwork=yes")):
    C.true("D1 amendment still refuses %s" % desc, forbidden_in("[Unit]\nRequires=wellforge-egress-guard.service\n%s\n" % line) != [])
C.check("D1 amendment admits exactly the guard lines", forbidden_in("[Unit]\n" + "\n".join(sorted(GUARD_LINES)) + "\n"), [])


for desc, line in (("a bounding set with a capability", "CapabilityBoundingSet=CAP_NET_ADMIN"),
                   ("an ambient capability", "AmbientCapabilities=CAP_NET_BIND_SERVICE"),
                   ("the deny-list form of address families", "RestrictAddressFamilies=~AF_UNIX"),
                   ("an extra address family", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_PACKET"),
                   ("the allowlist with trailing text", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 "),
                   ("a private network switch", "PrivateNetwork=no"), ("an IP allow", "IPAddressAllow=any")):
    C.true("S-3 amendment still refuses %s" % desc, forbidden_in("[Service]\n%s\n" % line) != [])
C.check("S-3 amendment admits exactly the restriction lines", forbidden_in("[Service]\n" + "\n".join(sorted(RESTRICTING_LINES)) + "\n"), [])
for path, data in list(dm.items()) + list(dl.items()):
    text = data.decode()
    C.check("%s: no network/egress/capability/loader key" % os.path.basename(path), forbidden_in(text), [])
    C.true("%s: no credential value or keychain read in a definition" % os.path.basename(path),
           "security" not in text and "find-generic-password" not in text)

# ── staging == production bytes; determinism ────────────────────────────────────────────────────────────
for plat, prod in (("darwin", dm), ("linux", dl)):
    st = render(plat, root=ROOT)
    lay = L.Layout(plat, root=ROOT)
    C.check("%s staging keys are prefixed" % plat, sorted(st), sorted(lay.service_definitions.values()))
    C.true("%s staging keys all under the root" % plat, all(k.startswith(ROOT + "/") for k in st))
    C.check("%s staging bytes == production bytes" % plat, [st[ROOT + k] for k in sorted(prod)], [prod[k] for k in sorted(prod)])
    C.true("%s staging content never names the staging root" % plat, all(ROOT.encode() not in v for v in st.values()))
    C.check("%s render is deterministic" % plat, render(plat), prod)
C.check("linux ignores lima_version (may be None)", render("linux", limav=None), dl)

# ── refusals: a value that could start a new directive or break a line ──────────────────────────────────
def bad_svc(plat, user):
    cfg = T.sample_config(plat)
    cfg["service"] = dict(cfg["service"], user=user)
    return cfg


for plat in ("darwin", "linux"):
    C.raises("%s: service user with newline" % plat, "config_invalid",
             lambda: render(plat, cfg=bad_svc(plat, "wellforge\nExecStartPre=/bin/sh")))
    C.raises("%s: service user with quote" % plat, "config_invalid", lambda: render(plat, cfg=bad_svc(plat, 'wf"x')))
    C.raises("%s: ops group with space" % plat, "config_invalid",
             lambda: render(plat, cfg=T.sample_config(plat, ops={"group": "ops x", "gid": 402})))
    C.raises("%s: slot name injecting a directive" % plat, "slot_refused",
             lambda: render(plat, cfg=T.sample_config(plat, credentials=[
                 {"name": "X\nExecStartPre=/bin/sh", "purpose": "harness:claude-code"}])))
    C.raises("%s: personal OAuth slot" % plat, "slot_refused",
             lambda: render(plat, cfg=T.sample_config(plat, credentials=[
                 {"name": "CLAUDE_CODE_OAUTH_TOKEN", "purpose": "harness:claude-code"}])))
    C.raises("%s: release id with newline" % plat, "config_invalid",
             lambda: render(plat, cfg=T.sample_config(plat, release_id="2.80.0-0123456789ab\nUser=root")))
    C.raises("%s: unknown capability key (AC-10)" % plat, "config_invalid",
             lambda: render(plat, cfg=T.sample_config(plat, network="egress")))
    for v in ("3.13\nExecStartPre=/bin/sh", "3.13%n", "3.13 x", '3.13"', "../x", "", None, "3.13\\x", "3.13$X"):
        C.raises("%s: python_version %r" % (plat, v), "config_invalid", lambda: render(plat, pyv=v))
C.raises("darwin: lima_version with newline", "config_invalid", lambda: render("darwin", limav="2.3.0\n<key>"))
C.raises("darwin: lima_version missing", "config_invalid", lambda: render("darwin", limav=None))
C.raises("platform mismatch between cfg and layout", "config_invalid",
         lambda: S.render(mac, T.sample_config("linux"), python_version=PYV, lima_version=LIMAV))

# The escaping helpers themselves (values that validation already keeps out still must not break a unit line).
C.check("ExecStart word: % and $ escaped, whitespace quoted", S._exec_arg("/a b%c$d", "t"), '"/a b%%c$$d"')
C.check("ExecStart word: plain path untouched", S._exec_arg("/opt/x", "t"), "/opt/x")
C.check("directive value: specifier escaped", S._spec("/x%y", "t"), "/x%%y")
for v in ("/x y", "/x\ny", '/x"y', "/x'y", "/x\\y", "/x\ty", "/x\x00", "/x\x7f", ""):
    C.raises("directive value %r refused" % v, "config_invalid", lambda: S._spec(v, "t"))
    if v != "/x y":                                    # whitespace alone is quoted, not refused, in ExecStart
        C.raises("ExecStart word %r refused" % v, "config_invalid", lambda: S._exec_arg(v, "t"))

# ── parse round trips and refusals ──────────────────────────────────────────────────────────────────────
C.check("parse(node plist) round-trips", S.parse(NODE_PLIST, dm[NODE_PLIST]), node)
C.check("parse(lima plist) round-trips", S.parse(LIMA_PLIST, dm[LIMA_PLIST]), lima)
pu = S.parse(U_NODE, dl[U_NODE])
C.check("parse(node unit) sections", sorted(pu), ["Install", "Service", "Unit"])
C.check("parse(node unit) service keys in order", list(pu["Service"]), [
    "Type", "User", "Group", "SupplementaryGroups", "UMask", "ExecStart", "LoadCredentialEncrypted", "Restart", "RestartSec",
    "RestartPreventExitStatus", "NoNewPrivileges", "ProtectSystem", "ReadWritePaths", "PrivateTmp", "RestrictSUIDSGID",
    "LockPersonality", "ProtectKernelTunables", "ProtectControlGroups", "ProtectHome", "PrivateDevices",
    "CapabilityBoundingSet", "AmbientCapabilities", "RestrictNamespaces", "RestrictAddressFamilies", "SystemCallArchitectures",
    "SystemCallFilter", "SystemCallErrorNumber", "ProtectKernelModules", "ProtectKernelLogs", "ProtectClock", "ProtectHostname",
    "RestrictRealtime"])
# WF-008C S-3: every recorded directive is present with its exact value (a dropped or weakened one fails here and in verify)
S3_WANT = {"ProtectHome": ["read-only"], "PrivateDevices": ["yes"], "CapabilityBoundingSet": [""], "AmbientCapabilities": [""],
           "RestrictNamespaces": ["yes"], "RestrictAddressFamilies": ["AF_UNIX AF_INET AF_INET6"],
           "SystemCallArchitectures": ["native"], "SystemCallFilter": ["@system-service"], "SystemCallErrorNumber": ["EPERM"],
           "ProtectKernelModules": ["yes"], "ProtectKernelLogs": ["yes"], "ProtectClock": ["yes"], "ProtectHostname": ["yes"],
           "RestrictRealtime": ["yes"]}
for k, want in S3_WANT.items():
    C.check("S-3: node unit %s=%s" % (k, want[0]), pu["Service"].get(k), want)
C.check("S-3: the eight directives the security review named are all set",
        sorted(k for k in ("ProtectHome", "PrivateDevices", "CapabilityBoundingSet", "RestrictNamespaces", "RestrictAddressFamilies",
                           "SystemCallFilter", "ProtectKernelModules", "ProtectKernelLogs") if k in pu["Service"]),
        sorted(["ProtectHome", "PrivateDevices", "CapabilityBoundingSet", "RestrictNamespaces", "RestrictAddressFamilies",
                "SystemCallFilter", "ProtectKernelModules", "ProtectKernelLogs"]))
C.check("S-3: ProtectHome keeps /run/user/<uid> reachable (read-only, never yes or tmpfs: the runtime socket is there)",
        pu["Service"]["ProtectHome"], ["read-only"])
C.check("S-3: no directive that breaks A20 or the same-uid runtime is set",
        [k for k in ("ProtectProc", "PrivateUsers", "PrivateNetwork", "IPAddressDeny", "RemoveIPC", "MemoryDenyWriteExecute")
         if k in pu["Service"]], [])
C.check("S-3: no capability can be granted (empty bounding and ambient sets)",
        (pu["Service"]["CapabilityBoundingSet"], pu["Service"]["AmbientCapabilities"]), ([""], [""]))
C.check("parse: empty SupplementaryGroups kept", pu["Service"]["SupplementaryGroups"], [""])
C.check("parse: ExecStart", pu["Service"]["ExecStart"][0].split(),
        [lin.python(PYV), "-I", "-S", "-B", lin.entry_script(REL), "service", "--config", lin.node_config])
C.check("parse(docker unit)", S.parse(U_DOCKER, dl[U_DOCKER]), {
    "Unit": {"Description": ["WellForge rootless Docker daemon (WF-008B)"], "ConditionUser": ["wellforge"]},
    "Service": {"Type": ["notify"], "NotifyAccess": ["all"], "Delegate": ["yes"], "KillMode": ["mixed"],
                "Environment": ["PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "HOME=%h", "XDG_RUNTIME_DIR=%t", "XDG_CONFIG_HOME=%h/.config",
                                "XDG_DATA_HOME=%h/.local/share"],
                "ExecStart": ["/usr/bin/dockerd-rootless.sh --config-file=/etc/wellforge/docker-daemon.json"],
                "ExecStartPost": ["/usr/bin/chmod 0600 %t/docker.sock"], "Restart": ["on-failure"], "RestartSec": ["30"]},
    "Install": {"WantedBy": ["default.target"]}})
C.check("parse(tmpfiles)", S.parse(U_TMP, dl[U_TMP]),
        {"entries": [["d", "/run/wellforge", "2750", "wellforge", "wellforge-ops", "-"]]})
C.raises("parse: garbage plist", "service_definition_mismatch", lambda: S.parse(NODE_PLIST, b"<plist><dict>"))
C.raises("parse: plist that is not a dict", "service_definition_mismatch",
         lambda: S.parse(NODE_PLIST, plistlib.dumps(["x"])))
C.raises("parse: continuation line", "service_definition_mismatch",
         lambda: S.parse(U_NODE, b"[Service]\nExecStart=/bin/true \\\n  --x\n"))
C.raises("parse: key outside a section", "service_definition_mismatch", lambda: S.parse(U_NODE, b"User=root\n"))
C.raises("parse: line without =", "service_definition_mismatch", lambda: S.parse(U_NODE, b"[Service]\nUser root\n"))
C.raises("parse: oversized", "service_definition_mismatch", lambda: S.parse(U_NODE, b"#" * (S.MAX_DEFINITION + 1)))
C.raises("parse: not UTF-8", "service_definition_mismatch", lambda: S.parse(U_NODE, b"[Service]\nUser=\xff\n"))
C.raises("parse: unknown kind", "service_definition_mismatch", lambda: S.parse("/etc/x.socket", b"[Socket]\n"))
C.check("parse: a .timer is a unit (the egress guard check timer, WF-008C D1 amendment)", S.parse("/etc/x.timer", b"[Timer]\nOnActiveSec=5s\n"), {"Timer": {"OnActiveSec": ["5s"]}})

# ── labels ──────────────────────────────────────────────────────────────────────────────────────────────
C.check("darwin labels", S.labels(mac), {"node_plist": "dev.wellforge.node", "lima_plist": "dev.wellforge.lima"})
C.check("linux labels", S.labels(lin), {"node_unit": "wellforge-node.service", "docker_user_unit": "wellforge-docker.service"})
C.check("staging labels unchanged", S.labels(L.Layout("darwin", root=ROOT)), S.labels(mac))
C.true("labels match the plists' Label", node["Label"] == S.labels(mac)["node_plist"] and lima["Label"] == S.labels(mac)["lima_plist"])

# ── external validators (read-only, on files rendered into the private temp dir) ─────────────────────────
VDIR = os.path.join(ROOT, "lint")
os.makedirs(VDIR, mode=0o700)
for path, data in list(dm.items()) + list(dl.items()):
    with open(os.path.join(VDIR, os.path.basename(path)), "wb") as f:
        f.write(data)
if sys.platform == "darwin" and os.path.exists("/usr/bin/plutil"):
    for path in (NODE_PLIST, LIMA_PLIST):
        r = subprocess.run(["/usr/bin/plutil", "-lint", os.path.join(VDIR, os.path.basename(path))],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
        C.check("plutil -lint %s" % os.path.basename(path), (r.returncode, r.stdout.decode().strip().endswith(": OK")), (0, True))
else:
    print("  plutil -lint: SKIPPED: not a verification (not darwin)")
sa = shutil.which("systemd-analyze")
if sa:
    # The installed paths, users and the user manager do not exist on a CI runner; those are environmental warnings.
    # A syntax problem (unknown key/section, unparsable value) is a failure.
    SYNTAX = ("Unknown key", "Unknown lvalue", "Unknown section", "Failed to parse", "Invalid", "Missing '='",
              "assignment outside of section")
    for path, user in ((U_NODE, False), (U_DOCKER, True)):
        argv = [sa] + (["--user"] if user else []) + ["verify", "--man=no", os.path.join(VDIR, os.path.basename(path))]
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        out = r.stdout.decode(errors="replace")
        C.check("systemd-analyze verify %s: no syntax finding" % os.path.basename(path),
                [ln for ln in out.splitlines() if any(s in ln for s in SYNTAX)], [])
else:
    print("  systemd-analyze verify: SKIPPED: not a verification (systemd-analyze not present)")

# WF-008C amendment: forgenode.imagestore (the effective classic-store check, its configuration, the preflight)
import forgenode_imagestore_cases  # noqa: E402
forgenode_imagestore_cases.run(C)

T.cleanup(ROOT)
print("forgenode-services: %d passed, %d failed" % (C.passed, C.failed))
sys.exit(1 if C.failed else 0)
