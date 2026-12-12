"""The in-container kernel model shared by the forgeworker suites (WF-008A T12, WF-008C): what a probe, a relay or a forwarder would
report from INSIDE a container created with given arguments, and the fake-daemon mixin whose attach stream carries that report.

Test-only. Extracted unchanged from forgeworker-backends.test.py so the run suite can drive controlled-egress through a REAL controller process
(WF-008C I11/I12). `ProbeHijack` expects `self.kernel` (a `Kernel`) on a `fakedocker.FakeDocker` subclass.
"""
import json
import re

from forgeworker.backends import container as CB

DELETE = object()


def set_path(obj, path, value):
    for p in path[:-1]:
        obj = obj[p]
    if value is DELETE:
        obj.pop(path[-1], None)
    elif callable(value):
        obj[path[-1]] = value(obj.get(path[-1]))
    else:
        obj[path[-1]] = value


def cmode(cfg):
    """The mode of a shipped-code container (probe, relay, forwarder), or None."""
    cmd = cfg.get("Cmd") or []
    return cmd[5] if len(cmd) >= 8 and cmd[:4] == [CB.PY, "-I", "-S", "-c"] else None


def mib(text):
    m = re.search(r"size=(\d+)m", text)
    return int(m.group(1)) * 1024 * 1024 if m else None


class Kernel:
    """What the process INSIDE a container would observe: an honest model of a Linux kernel under Docker that honours the create
    arguments, plus `tamper` (path -> value or DELETE, applied last): a daemon that accepts the arguments and runs the process
    otherwise. The backend never sees this object; it only reads the report the "container" prints."""

    def __init__(self):
        self.tamper = {}
        self.answers = {}              # "host:port" -> result
        self.exit_code = 0
        self.stale = False             # a report that answers another challenge
        self.garbage = None            # raw bytes instead of the report
        self.gateway = "172.17.0.1"
        self.observed = []             # (mode, container name) per report
        self.egress_tamper = {}        # WF-008C: path inside the probe's `egress` observation -> value
        self.ready_tamper = {}         # WF-008C: mode (relay|forward) -> {path inside the readiness line: value}
        self.relay_log = []            # WF-008C: JSON records the relay prints after its readiness line

    def ready(self, c, mode, conf):
        """The readiness line of a relay or forwarder: what its own kernel would show it under these create arguments."""
        cfg, hc = c["Config"], c["HostConfig"]
        uid, _, gid = str(cfg.get("User") or "0").partition(":")
        uid, gid = int(uid), int(gid or uid)
        caps = "0000000000000000" if "ALL" in (hc.get("CapDrop") or []) else "00000000a80425fb"
        rep = {"binding_digest": conf["binding_digest"], "policy_digest": conf["policy_digest"],
               "obs": {"uid": uid, "euid": uid, "gid": gid, "groups": [gid],
                       "status": {k: caps for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")} | {
                           "NoNewPrivs": "1" if "no-new-privileges" in (hc.get("SecurityOpt") or []) else "0", "Seccomp": "2"},
                       "root_write_errno": 30 if hc.get("ReadonlyRootfs") else 0, "pids_max": hc.get("PidsLimit"), "memory_max": hc.get("Memory"),
                       "ttl_s": conf["ttl_s"], "nameservers": ["127.0.0.11"]}}
        for path, value in self.ready_tamper.get(mode, {}).items():
            set_path(rep, path, value)
        return rep

    def egress(self, fake, c, params):
        """What a worker-uid probe in the pod sees of the enforcement plane: the honest answer follows from the create arguments (an
        `/egress` bind is visible, the socket only through it) and from a forwarder in THIS pod plus a relay, both running."""
        hc = c["HostConfig"]
        sid = (hc.get("NetworkMode") or "")[len("container:"):]
        has_dir = any(b.split(":")[1] == "/egress" for b in hc.get("Binds") or [])

        def running(mode, pred):
            return any(o["State"]["Running"] and cmode(o["Config"]) == mode and pred(o) for o in fake.containers.values())
        fwd = running("forward", lambda o: o["HostConfig"].get("NetworkMode") == "container:" + sid)
        relay = running("relay", lambda o: True)
        up = fwd and relay
        eg = {"udp": {"%s:%s" % tuple(t): "unreachable" for t in params.get("udp_targets", [])}, "egress_dir": has_dir,
              "relay_socket": "connected" if has_dir else "errno:2",
              "proxy": {"deny_host": "403" if up else "unreachable", "deny_ip": "403" if up else "unreachable", "deny_port": "403" if up else "unreachable",
                        "deny_method": "405" if up else "unreachable", "sni_mismatch": "refused:SSLEOFError" if up else "refused:unreachable",
                        "positive": "ok" if up else "refused:unreachable"}}
        for path, value in self.egress_tamper.items():
            set_path(eg, path, value)
        return eg

    def observe(self, fake, c, mode, params):
        cfg, hc = c["Config"], c["HostConfig"]
        uid, _, gid = str(cfg.get("User") or "0").partition(":")
        uid, gid = int(uid), int(gid or uid)
        caps = "0000000000000000" if "ALL" in (hc.get("CapDrop") or []) else "00000000a80425fb"
        tm = (hc.get("Tmpfs") or {}).get("/tmp", "")
        mounts = [{"mp": "/", "fstype": "overlay", "source": "overlay", "opts": "ro,relatime"}, {"mp": "/proc", "fstype": "proc", "source": "proc", "opts": "rw"},
                  {"mp": "/dev", "fstype": "tmpfs", "source": "tmpfs", "opts": "rw"}, {"mp": "/dev/pts", "fstype": "devpts", "source": "devpts", "opts": "rw"},
                  {"mp": "/sys", "fstype": "sysfs", "source": "sysfs", "opts": "ro"}, {"mp": "/sys/fs/cgroup", "fstype": "cgroup2", "source": "cgroup", "opts": "ro"},
                  {"mp": "/etc/hosts", "fstype": "ext4", "source": "/dev/vda", "opts": "rw"}, {"mp": "/etc/resolv.conf", "fstype": "ext4", "source": "/dev/vda", "opts": "rw"},
                  {"mp": "/tmp", "fstype": "tmpfs", "source": "tmpfs", "opts": "rw,nosuid,noexec"}]
        for path in sorted(p for p in (hc.get("Tmpfs") or {}) if p != "/tmp"):
            mounts.append({"mp": path, "fstype": "tmpfs", "source": "tmpfs", "opts": "rw,nosuid,noexec"})
        for b in hc.get("Binds") or []:
            vol, dest = b.split(":")[:2]
            mounts.append({"mp": dest, "fstype": "ext4", "source": "/var/lib/docker/volumes/%s/_data" % vol, "opts": "rw"})
        mode_net = hc.get("NetworkMode")
        probes = {}
        targets = [tuple(t) for t in params.get("targets", [])]
        if mode == "preflight":
            targets += [(self.gateway, 2375), (self.gateway, 2376)]
        for host, port in targets:
            key = "%s:%s" % (host, port)
            if mode_net == "none" or (mode_net or "").startswith("container:"):
                probes[key] = "unresolved" if host.endswith(".internal") else "unreachable"
            else:
                probes[key] = "timeout"
            probes[key] = self.answers.get(key, probes[key])
        net = {"probes": probes}
        if mode == "preflight":
            net["gateway"] = self.gateway
        else:
            pod = None
            if params.get("pod_port"):
                sid = (mode_net or "")[len("container:"):]
                sb = fake.containers.get(sid)
                ok = False
                if sb is not None and sb["State"]["Running"]:
                    cmd = sb["Config"].get("Cmd") or []
                    ok = len(cmd) >= 8 and cmd[5] == "sandbox" and json.loads(cmd[7]).get("port") == params["pod_port"]
                pod = "connected" if ok else "unreachable"
            bridge = mode_net not in ("none",) and not (mode_net or "").startswith("container:")
            net.update({"ifaces": ["eth0", "lo"] if bridge else ["lo"], "loopback": "connected", "pod": pod})
        obs = {"net": net}
        if mode == "egress":
            obs["egress"] = self.egress(fake, c, params)
        if mode != "preflight":
            obs.update({
                "ids": {"uid": uid, "euid": uid, "gid": gid, "egid": gid, "groups": [gid]},
                "status": {"CapInh": caps, "CapPrm": caps, "CapEff": caps, "CapBnd": caps, "CapAmb": caps,
                           "NoNewPrivs": "1" if "no-new-privileges" in (hc.get("SecurityOpt") or []) else "0", "Seccomp": "2"},
                "apparmor": {"enabled": "Y", "current": "docker-default (enforce)"},
                "root": {"write_errno": 30 if hc.get("ReadonlyRootfs") else 0},
                "tmp": {"mode": 0o700, "uid": uid, "gid": gid, "size": mib(tm)},
                "mounts": mounts,
                "cgroup": {"memory_max": hc.get("Memory"), "swap_max": (hc.get("MemorySwap") or 0) - (hc.get("Memory") or 0), "pids_max": hc.get("PidsLimit"),
                           "cpu_max": "%d 100000" % (hc.get("NanoCpus", 0) // 10000)},
                "sockets": [], "env": [e.split("=")[0] for e in cfg.get("Env") or []] + ["HOSTNAME"],
                "pid1": "/sbin/docker-init -- python3" if hc.get("Init") else "python3"})
        for path, value in self.tamper.items():
            if path[0] in obs:
                set_path(obs, path, value)
        self.observed.append((mode, c["Name"]))
        return obs



class ProbeHijack:
    """Mixin for a `fakedocker.FakeDocker`: containers that run the shipped probe, relay or forwarder answer through `self.kernel`."""

    def _hijack(self, conn, entry, h):
        with self.lock:
            c = self.containers[h.cid]
            cmd = c["Config"].get("Cmd") or []
            probe = len(cmd) >= 8 and cmd[:4] == [CB.PY, "-I", "-S", "-c"] and cmd[5] in ("profile", "sandbox", "preflight", "egress", "relay", "forward")
            if probe and cmd[5] in ("relay", "forward"):          # WF-008C: the readiness line, then (the relay) its connection log
                mode, challenge, conf = cmd[5], cmd[6], json.loads(cmd[7])
                c["_probe"] = mode
                line = dict(self.kernel.ready(c, mode, conf), challenge=challenge, mode=mode)
                payload = json.dumps(line).encode() + b"\n"
                if mode == "relay":
                    payload += b"".join(json.dumps(r).encode() + b"\n" for r in self.kernel.relay_log)
            elif probe:
                mode, challenge, params = cmd[5], cmd[6], json.loads(cmd[7])
                c["_probe"] = mode
                k = self.kernel
                if k.garbage is not None:
                    payload = k.garbage
                else:
                    line = json.dumps({"challenge": "stale" if k.stale else challenge, "mode": mode, "obs": k.observe(self, c, mode, params)})
                    payload = line.encode() + b"\n"
        if not probe:
            return super()._hijack(conn, entry, h)
        conn.sendall(("HTTP/1.1 101 UPGRADED\r\nContent-Type: application/vnd.docker.raw-stream\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n"
                      "Api-Version: %s\r\n\r\n" % self.api_version).encode())
        entry["responded"] = True
        step = max(1, len(payload) // 3)
        for i in range(0, len(payload), step):                       # several frames: the reader must reassemble
            conn.sendall(self.frame(1, payload[i:i + step]))

    def _container_start(self, cid):
        super()._container_start(cid)
        c = self.containers[cid]
        if c.get("_probe") in ("profile", "preflight", "egress"):
            self._exit(c, self.kernel.exit_code)
        if getattr(self, "start_hook", None):
            self.start_hook(c)

