"""The single source of every WF-008B path, owner, group and mode (plan §2). Standard library only.

Every other forgenode module asks a `Layout` where something lives and who must own it. Nothing restates a path.
`root` is a staging prefix: "" in production, a private temporary directory in tests. Paths that the OS or a service
manager fixes (the System keychain, `/usr/bin/security`, `/run/user/<uid>`) are listed but never prefixed by `root`,
because staging cannot relocate them; `entries()` lists only what the installer creates.

Owners and groups are symbolic (`root`, `service`, `ops`). `resolve_ids` maps them to numbers for one host. A staging
install maps all three to the test uid/gid.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

PLATFORMS = ("darwin", "linux")

SERVICE_LABEL = "dev.wellforge.node"          # launchd label of the control-plane job (the bootstrap)
LIMA_LABEL = "dev.wellforge.lima"             # launchd label of the Lima VM job
LIMA_INSTANCE = "wellforge-node"
KEYCHAIN_SERVICE = "dev.wellforge.node"       # System-keychain item service attribute; the account is the slot name
SYSTEM_KEYCHAIN = "/Library/Keychains/System.keychain"
SECURITY_BIN = "/usr/bin/security"
SHASUM_BIN = {"darwin": "/usr/bin/shasum", "linux": "/usr/bin/sha256sum"}
SYSTEMD_CREDS_BIN = "/usr/bin/systemd-creds"
# Linux (WF-008C, installed-node integration closure): the unit loads the WHOLE credentials directory with one
# `LoadCredentialEncrypted=wellforge:<credentials dir>` line, so a slot that is not stored is simply not loaded (the unit no
# longer fails with 243 and the service stays up). systemd names each file's credential `wellforge_<file name>`, the name
# `credential set` encrypts it under and the Vault reads from $CREDENTIALS_DIRECTORY.
SYSTEMD_CREDENTIAL_PREFIX = "wellforge"


def systemd_credential_id(name):
    """The systemd credential id of slot `name`: `wellforge_<NAME>.cred` (prefix + "_" + the file name in the directory)."""
    return "%s_%s.cred" % (SYSTEMD_CREDENTIAL_PREFIX, name)


# Exit codes of the bootstrap and the service (plan §6). 0 stops the service manager from restarting a refusal.
EXIT_STOPPED = 0
EXIT_FIRST_STAGE = 3
EXIT_INTERNAL = 70
EXIT_TRANSIENT = 75
RESTART_THROTTLE_S = 30

STATUS_SCHEMA = "wellforge-node-status/1"
CONFIG_SCHEMA = "wellforge-node-config/1"
RELEASE_SCHEMA = "wellforge-node-release/1"
CLOUD_CONNECTED = "unavailable (WF-008C)"

_NAMES = {
    "darwin": {"service": "_wellforge", "ops": "_wellforge_ops", "root_group": "wheel"},
    "linux": {"service": "wellforge", "ops": "wellforge-ops", "root_group": "root"},
}
# macOS uses the root-owned CommandLineTools git: /usr/bin/git is the xcrun shim, which executes xcode-select (refused).
GIT = {
    "darwin": ("/Library/Developer/CommandLineTools/usr/bin/git", "/Library/Developer/CommandLineTools/usr/libexec/git-core"),
    "linux": ("/usr/bin/git", "/usr/lib/git-core"),
}
REFUSED_GIT = {"darwin": ("/usr/bin/git",), "linux": ()}


@dataclass(frozen=True)
class Entry:
    """One installer-created path: `kind` dir|file, symbolic `owner`/`group`, exact `mode`. An `optional` entry is
    administrator-managed configuration the installer does not create: `verify` accepts its absence, never a wrong owner,
    mode or kind when present."""
    key: str
    path: str
    kind: str
    owner: str
    group: str
    mode: int
    optional: bool = False


class Layout:
    def __init__(self, platform, root=""):
        if platform not in PLATFORMS:
            from .errors import NodeError
            raise NodeError("unsupported_platform", "platform %r is not supported" % (platform,),
                            "run on macOS (darwin) or Linux")
        if root and (not os.path.isabs(root) or root != os.path.normpath(root) or root == "/"):
            raise ValueError("the staging root must be an absolute, normalized path other than /")
        self.platform = platform
        self.root = root
        n = _NAMES[platform]
        self.service_user = n["service"]
        self.ops_group = n["ops"]
        self.root_group = n["root_group"]
        self.git, self.git_exec_path = GIT[platform]

    # ── prefixing ─────────────────────────────────────────────────────────────────────────────────
    def p(self, path):
        """`path` (absolute, production) under the staging root."""
        return self.root + path if self.root else path

    # ── fixed production paths (all go through `p`) ────────────────────────────────────────────────
    @property
    def install_root(self):
        return self.p("/Library/WellForge" if self.platform == "darwin" else "/opt/wellforge")

    @property
    def releases_dir(self):
        return self.install_root + "/releases"

    @property
    def incoming_dir(self):
        return self.install_root + "/incoming"

    def release_dir(self, release_id):
        if not release_id or "/" in release_id or release_id.startswith("."):
            raise ValueError("bad release id %r" % (release_id,))
        return self.releases_dir + "/" + release_id

    # The interpreter and Lima live OUTSIDE the release, keyed by their own pinned version (review B6): WF-008A's node.json
    # records the interpreter path and every attempt requires realpath(sys.executable) to equal it, so a WellForge-only
    # upgrade must not move it. A new python artifact is a new path: `upgrade` refuses it (re-provisioning is required).
    @staticmethod
    def _version(v):
        if not v or "/" in v or v.startswith(".") or v != v.strip():
            raise ValueError("bad artifact version %r" % (v,))
        return v

    def python_home(self, version):
        return "%s/python/%s" % (self.install_root, self._version(version))

    def python(self, version):
        """The REAL file (never the `python3` symlink, which the bundle does not contain: review B1)."""
        return self.python_home(version) + "/bin/python3.13"

    def lima_dir(self, version):
        return "%s/lima/%s" % (self.install_root, self._version(version))

    def limactl(self, version):
        return self.lima_dir(version) + "/bin/limactl"

    def entry_script(self, release_id):
        return self.release_dir(release_id) + "/wellforge/forge-node.py"

    @property
    def etc_dir(self):
        return self.p("/Library/WellForge/etc" if self.platform == "darwin" else "/etc/wellforge")

    @property
    def node_config(self):
        return self.etc_dir + "/deployment.json"

    @property
    def operators_config(self):
        return self.etc_dir + "/operators.json"

    @property
    def egress_catalogue(self):
        """WF-008C I1: the protected controlled-egress catalogue, administrator-managed like `deployment.json` (root 0644;
        the service reads it, never writes it). Optional: a node without it refuses every controlled-egress run."""
        return self.etc_dir + "/egress.json"

    @property
    def adapters_config(self):
        """WF-008C: the node's execution adapters (`forge-node adapters set`, root 0644; the service reads, never writes).
        Optional: a node without it offers no adapter, so every submit is refused `harness_unavailable`."""
        return self.etc_dir + "/adapters.json"

    @property
    def authorizations_dir(self):
        """WF-008C A1: the one-shot attempt authorizations, one root-owned file per credential-bearing attempt
        (`<record_id>.json`, root 0644), written by `forge-node authorize-attempt`; the service reads, never writes."""
        return self.etc_dir + "/attempt-authorizations"

    @property
    def docker_daemon_config(self):
        """Linux only (WF-008C amendment, 2026-12-14): the root-owned configuration of the node's rootless dockerd (root
        0644), passed by the user unit with `--config-file`, so dockerd reads only this file: the classic image store
        (forgenode/imagestore.py). Kept by `uninstall` like deployment.json (removed with `--purge-state`)."""
        return self.etc_dir + "/docker-daemon.json" if self.platform == "linux" else None

    @property
    def credentials_dir(self):
        """Linux only: systemd encrypted credentials (ciphertext at rest)."""
        return self.etc_dir + "/credentials" if self.platform == "linux" else None

    def credential_file(self, name):
        d = self.credentials_dir
        return None if d is None else "%s/%s.cred" % (d, name)

    @property
    def product_uuid(self):
        """Linux only: the root-owned DMI product uuid copy WF-008A reads (forgeworker.node.LINUX_HOST_UUID_FILE)."""
        return self.p("/etc/wellforge/product_uuid") if self.platform == "linux" else None

    @property
    def data_root(self):
        return self.p("/Library/Application Support/WellForge" if self.platform == "darwin" else "/var/lib/wellforge")

    @property
    def state_dir(self):
        return self.data_root + "/state"

    @property
    def home_dir(self):
        return self.data_root + "/home"

    @property
    def lima_home(self):
        return self.data_root + "/lima" if self.platform == "darwin" else None

    @property
    def vm_disk(self):
        """The Lima instance disk (macOS): the VM identity layer WF-008A's node record binds. Lima 2.x names it `disk`
        (pkg/limatype/filenames: Disk; `diffdisk` is only the legacy name of migrated instances), and `limactl create`
        writes it (observed: Lima 2.3.0, vz, WF-008B window)."""
        return "%s/%s/disk" % (self.lima_home, LIMA_INSTANCE) if self.platform == "darwin" else None

    @property
    def runtime_data_root(self):
        """The runtime's data-root evidence, registered with WF-008A at install and re-read by the service: the Lima
        instance disk (macOS), the rootless Docker data root (Linux). One definition for both sides."""
        return self.vm_disk if self.platform == "darwin" else self.home_dir + "/.local/share/docker"

    @property
    def logs_dir(self):
        return self.data_root + "/logs" if self.platform == "darwin" else None

    @property
    def bootstrap_log_dir(self):
        return self.p("/Library/Logs/WellForge") if self.platform == "darwin" else None

    @property
    def bootstrap_log(self):
        d = self.bootstrap_log_dir
        return None if d is None else d + "/bootstrap.log"

    @property
    def lima_launch_log(self):
        """The Lima launcher's root-only log (launchd's stdout/stderr for dev.wellforge.lima, A18): the launcher's own
        lines before the drop. Lima's output goes to `<logs>/lima.log`, opened by the launcher after the verified drop."""
        d = self.bootstrap_log_dir
        return None if d is None else d + "/lima-launch.log"

    @property
    def ipc_dir(self):
        return self.data_root + "/ipc" if self.platform == "darwin" else self.p("/run/wellforge")

    @property
    def status_file(self):
        return self.ipc_dir + "/status.json"

    def docker_socket(self, service_uid):
        if self.platform == "darwin":
            return "%s/%s/sock/docker.sock" % (self.lima_home, LIMA_INSTANCE)
        return "/run/user/%d/docker.sock" % int(service_uid)

    # ── service definitions ───────────────────────────────────────────────────────────────────────
    @property
    def service_definitions(self):
        """{key: path}: what `services.py` renders and `verify` byte-compares."""
        if self.platform == "darwin":
            return {"node_plist": self.p("/Library/LaunchDaemons/%s.plist" % SERVICE_LABEL),
                    "lima_plist": self.p("/Library/LaunchDaemons/%s.plist" % LIMA_LABEL)}
        return {"node_unit": self.p("/etc/systemd/system/wellforge-node.service"),
                "docker_user_unit": self.p("/etc/systemd/user/wellforge-docker.service"),
                "tmpfiles": self.p("/etc/tmpfiles.d/wellforge.conf"),
                # WF-008C D1 amendment (2026-12-22): the guest-local egress guard (forgenode/egressguard.py)
                "egress_guard_unit": self.p("/etc/systemd/system/wellforge-egress-guard.service"),
                "egress_guard_check_unit": self.p("/etc/systemd/system/wellforge-egress-guard-check.service"),
                "egress_guard_timer": self.p("/etc/systemd/system/wellforge-egress-guard-check.timer")}

    # ── the installer-created table (plan §2) ──────────────────────────────────────────────────────
    def entries(self):
        e = [
            Entry("install_root", self.install_root, "dir", "root", "root", 0o755),
            Entry("releases", self.releases_dir, "dir", "root", "root", 0o755),
            Entry("python_root", self.install_root + "/python", "dir", "root", "root", 0o755),
            Entry("incoming", self.incoming_dir, "dir", "root", "root", 0o700),   # created 0700 BEFORE any copy (B1)
            Entry("etc", self.etc_dir, "dir", "root", "root", 0o755),
            Entry("node_config", self.node_config, "file", "root", "root", 0o644),
            Entry("operators_config", self.operators_config, "file", "root", "root", 0o644),
            Entry("egress_catalogue", self.egress_catalogue, "file", "root", "root", 0o644, optional=True),
            Entry("adapters_config", self.adapters_config, "file", "root", "root", 0o644, optional=True),
            Entry("authorizations", self.authorizations_dir, "dir", "root", "root", 0o755),
            Entry("data_root", self.data_root, "dir", "root", "root", 0o755),
            Entry("state", self.state_dir, "dir", "service", "service", 0o700),
            Entry("home", self.home_dir, "dir", "service", "service", 0o700),
        ]
        if self.platform == "darwin":
            e += [
                Entry("lima_root", self.install_root + "/lima", "dir", "root", "root", 0o755),
                Entry("lima_home", self.lima_home, "dir", "service", "service", 0o700),
                Entry("logs", self.logs_dir, "dir", "service", "service", 0o700),
                Entry("bootstrap_logs", self.bootstrap_log_dir, "dir", "root", "root", 0o700),
                Entry("ipc", self.ipc_dir, "dir", "service", "ops", 0o750),
            ]
        else:
            e += [
                Entry("credentials", self.credentials_dir, "dir", "root", "root", 0o700),
                Entry("product_uuid", self.product_uuid, "file", "root", "root", 0o444),
                Entry("docker_daemon_config", self.docker_daemon_config, "file", "root", "root", 0o644),
            ]
            # /run/wellforge is created at every boot by systemd-tmpfiles from the tmpfiles entry; verify checks it live.
        for key, path in sorted(self.service_definitions.items()):
            e.append(Entry(key, path, "file", "root", "root", 0o644))
        return e

    def resolve_ids(self, *, service_uid, service_gid, ops_gid, root_gid=0):
        """{symbol: (uid, gid)} for owners and groups on this host."""
        return {"owner": {"root": 0, "service": service_uid},
                "group": {"root": root_gid, "service": service_gid, "ops": ops_gid}}


def staging_ids():
    """In a staging install every symbolic owner and group is the test process's own uid/gid."""
    uid, gid = os.geteuid(), os.getegid()
    return {"owner": {"root": uid, "service": uid}, "group": {"root": gid, "service": gid, "ops": gid}}
