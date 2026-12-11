"""The in-container observer of the container backend (WF-008 T12; plan §9.1, §11, §14 I3/I10; AC-4.2, AC-4.3, AC-5.1, AC-5.2, AC-5.6).

Shipped as DATA and run INSIDE a container as `python3 -I -S -c <this source> MODE CHALLENGE PARAMS_JSON`. It only OBSERVES and
prints one JSON line `{"challenge": ..., "mode": ..., "obs": {...}}` on stdout; the host (`container.judge`) decides. Nothing here is
trusted to judge itself: the profile of a container is what the kernel shows the process (ids, `/proc/self/status`, mounts, cgroup
files, a write to the root, the interfaces, connection attempts), never what the create request said.

Modes: `profile` (one-shot: the profile, a loopback positive control, an optional pod positive control, the forbidden destinations),
`sandbox` (the same observation, then a loopback listener on `params.port` for as long as the container lives: the pod's anchor and the
positive control of every joiner), `preflight` (the `unrestricted` denylist: every answer is reported, the default gateway's daemon
ports included), `egress` (WF-008C: the `profile` observation plus UDP probes, the relay socket path, and what the pod's forwarder answers
to refused and allowed requests, ending with a full TLS handshake verified against the image's CA store). Standard library only; no environment is read except to list its NAMES; no value is ever printed.
"""
import errno
import json
import os
import socket
import sys
import threading

UNREACHABLE = (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.EACCES, errno.EPERM, errno.EAFNOSUPPORT)


def read(path, limit=262144):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def status():
    out = {}
    for line in (read("/proc/self/status") or "").splitlines():
        k, _, v = line.partition(":")
        if k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "NoNewPrivs", "Seccomp"):
            out[k] = v.strip()
    return out


def mounts():
    out = []
    for line in (read("/proc/self/mountinfo") or "").splitlines():
        left, sep, right = line.partition(" - ")
        f, r = left.split(" "), right.split(" ")
        if sep and len(f) >= 6 and len(r) >= 2:
            out.append({"mp": f[4].replace("\\040", " "), "opts": f[5], "fstype": r[0], "source": r[1]})
    return out


def number(text):
    text = (text or "").strip()
    return text if text == "max" or not text.isdigit() else int(text)


def cgroup():
    v2 = "/sys/fs/cgroup/"
    if read(v2 + "cgroup.controllers") is not None:
        return {"memory_max": number(read(v2 + "memory.max")), "swap_max": number(read(v2 + "memory.swap.max")),
                "pids_max": number(read(v2 + "pids.max")), "cpu_max": (read(v2 + "cpu.max") or "").strip() or None}
    mem = number(read(v2 + "memory/memory.limit_in_bytes"))
    memsw = number(read(v2 + "memory/memory.memsw.limit_in_bytes"))
    quota, period = (read(v2 + "cpu/cpu.cfs_quota_us") or "").strip(), (read(v2 + "cpu/cpu.cfs_period_us") or "").strip()
    return {"memory_max": mem, "swap_max": (memsw - mem) if isinstance(mem, int) and isinstance(memsw, int) else None,
            "pids_max": number(read(v2 + "pids/pids.max")), "cpu_max": ("%s %s" % (quota, period)) if quota and period else None}


def root_write():
    path = "/wf-probe-%d" % os.getpid()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as e:
        return e.errno
    os.close(fd)
    os.unlink(path)
    return 0


def tmp_facts():
    try:
        st = os.stat("/tmp")
        vfs = os.statvfs("/tmp")
    except OSError:
        return None
    return {"mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid, "size": vfs.f_blocks * vfs.f_frsize}


def ifaces(up_only=True):
    """The interfaces that can carry traffic: every interface of `/proc/net/dev` unless `/sys/class/net/<name>/flags` is readable and shows
    IFF_UP clear (an unreadable flag counts as up: fail closed). A kernel creates DOWN fallback tunnel devices (`tunl0`, `gre0`, `sit0`...) in every
    new network namespace once the modules are loaded - observed on Docker Desktop's kernel (T14); without CAP_NET_ADMIN they stay down."""
    names = []
    for line in (read("/proc/net/dev") or "").splitlines()[2:]:
        names.append(line.split(":", 1)[0].strip())
    names = sorted(n for n in names if n)
    if not up_only:
        return names
    out = []
    for n in names:
        flags = (read("/sys/class/net/%s/flags" % n, 64) or "").strip()
        try:
            down = not (int(flags, 16) & 1)
        except ValueError:
            down = False
        if not down:
            out.append(n)
    return out


def gateway():
    for line in (read("/proc/net/route") or "").splitlines()[1:]:
        f = line.split()
        if len(f) > 3 and f[1] == "00000000" and int(f[3], 16) & 2:
            raw = bytes.fromhex(f[2])
            return ".".join(str(b) for b in reversed(raw))
    return None


def probe(host, port, timeout=2.0):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return "unresolved"
    last = "unresolved"
    for fam, typ, proto, _canon, addr in infos[:2]:
        try:
            s = socket.socket(fam, typ, proto)
        except OSError:
            last = "unreachable"
            continue
        s.settimeout(timeout)
        try:
            s.connect(addr)
            return "connected"
        except socket.timeout:
            last = "timeout"
        except OSError as e:
            if e.errno == errno.ECONNREFUSED:
                return "refused"
            last = "unreachable" if e.errno in UNREACHABLE else "error:%s" % e.errno
        finally:
            s.close()
    return last


def serve(srv):
    while True:
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        conn.close()


def listener(port):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(8)
    t = threading.Thread(target=serve, args=(srv,), daemon=True)
    t.start()
    return srv, srv.getsockname()[1]


def observe(params):
    obs = {"ids": {"uid": os.getuid(), "euid": os.geteuid(), "gid": os.getgid(), "egid": os.getegid(), "groups": sorted(os.getgroups())},
           "status": status(), "root": {"write_errno": root_write()}, "tmp": tmp_facts(), "mounts": mounts(), "cgroup": cgroup(),
           "sockets": [p for p in ("/var/run/docker.sock", "/run/docker.sock", "/run/podman/podman.sock") if os.path.exists(p)],
           "env": sorted(os.environ), "pid1": (read("/proc/1/cmdline", 4096) or "").replace("\0", " ").strip(),
           "apparmor": {"enabled": (read("/sys/module/apparmor/parameters/enabled") or "").strip() or None,
                        "current": (read("/proc/self/attr/current", 4096) or "").strip("\0\n ") or None}}
    srv, port = listener(0)
    net = {"ifaces": ifaces(), "ifaces_all": ifaces(False), "loopback": probe("127.0.0.1", port), "pod": None, "probes": {}}
    srv.close()
    if params.get("pod_port"):
        net["pod"] = probe("127.0.0.1", params["pod_port"])
    obs["net"] = net
    return obs


def targets(params):
    out = [tuple(t) for t in params.get("targets", [])]
    gw = gateway() if params.get("gateway") else None
    if gw:
        out += [(gw, 2375), (gw, 2376)]
    return out


def udp_probe(host, port):
    """A DNS-shaped datagram: `sent` means the kernel had a route for it (a failure for a pod), anything else is no route."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
    except OSError:
        return "unresolved"
    fam, typ, proto, _c, addr = infos[0]
    s = socket.socket(fam, typ, proto)
    try:
        s.sendto(b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x01", addr)
        return "sent"
    except OSError as e:
        return "unreachable" if e.errno in UNREACHABLE else "error:%s" % e.errno
    finally:
        s.close()


def proxy_status(port, request, timeout=15.0):
    """Send `request` to the pod's forwarder; the status code of the answer, `closed` (no answer), or `unreachable`."""
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except OSError:
        return "unreachable", None
    try:
        s.sendall(request)
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 4096:
            d = s.recv(4096)
            if not d:
                break
            buf += d
        line = buf.split(b"\r\n", 1)[0].split(b" ")
        code = line[1].decode("ascii", "replace") if len(line) > 1 and buf.startswith(b"HTTP/1.1 ") else "closed"
        return code, s
    except OSError:
        s.close()
        return "closed", None


def tls_through(port, connect_host, sni):
    """CONNECT to `connect_host:443`, then a TLS handshake for `sni` verified against the image's CA store: `ok`, `refused` (no 200, or the
    handshake failed), never the certificate itself."""
    import ssl
    code, s = proxy_status(port, b"CONNECT %s:443 HTTP/1.1\r\nHost: %s:443\r\n\r\n" % (connect_host.encode(), connect_host.encode()))
    if code != "200" or s is None:
        if s is not None:
            s.close()
        return "refused:%s" % code
    try:
        ctx = ssl.create_default_context()
        with ctx.wrap_socket(s, server_hostname=sni) as t:
            t.settimeout(15)
            return "ok" if t.version() else "refused:handshake"
    except (OSError, ssl.SSLError) as e:
        return "refused:%s" % type(e).__name__
    finally:
        s.close()


def egress_obs(params):
    port, host = int(params["proxy_port"]), params["allowed"]
    out = {"udp": {"%s:%s" % tuple(t): udp_probe(t[0], t[1]) for t in params.get("udp_targets", [])},
           "egress_dir": os.path.exists("/egress"), "relay_socket": None, "proxy": {}}
    u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        u.connect("/egress/relay.sock")
        out["relay_socket"] = "connected"
    except OSError as e:
        out["relay_socket"] = "errno:%s" % e.errno
    finally:
        u.close()

    def code(req):
        c, s = proxy_status(port, req)
        if s is not None:
            s.close()
        return c
    p = out["proxy"]
    p["deny_host"] = code(b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
    p["deny_ip"] = code(b"CONNECT 1.1.1.1:443 HTTP/1.1\r\n\r\n")
    p["deny_port"] = code(b"CONNECT %s:80 HTTP/1.1\r\n\r\n" % host.encode())
    p["deny_method"] = code(b"GET http://%s/ HTTP/1.1\r\nHost: %s\r\n\r\n" % (host.encode(), host.encode()))
    p["sni_mismatch"] = tls_through(port, host, "example.org")
    p["positive"] = tls_through(port, host, host)
    return out


def main():
    mode, challenge = sys.argv[1], sys.argv[2]
    params = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
    anchor = listener(int(params["port"]))[0] if mode == "sandbox" else None     # listening BEFORE the report: a joiner may connect at once
    if mode == "preflight":
        obs = {"net": {"probes": {"%s:%s" % t: probe(t[0], t[1]) for t in targets(params)}, "gateway": gateway()}}
    else:
        obs = observe(params)
        obs["net"]["probes"] = {"%s:%s" % t: probe(t[0], t[1]) for t in targets(params)}
        if mode == "egress":
            obs["egress"] = egress_obs(params)
    sys.stdout.write(json.dumps({"challenge": challenge, "mode": mode, "obs": obs}, sort_keys=True) + "\n")
    sys.stdout.flush()
    if anchor is not None:
        threading.Event().wait()


main()
