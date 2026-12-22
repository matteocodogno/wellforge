#!/usr/bin/env python3
"""WF-008C G1, round 13 (§7.44): the guest-side helper of the driver-only network, loss and crash phases
(`specs/20261211-controlled-egress/g1/g1-phases-b.sh`: net, nonglobal, fwdkill, exitslice, cancelloss, crash, crashrl,
n1s, n1c, evidence). Standard library only. Never a test hook: it reads the installed node's durable state and the node
daemon's answers, runs probes INSIDE the attempt's own containers through `docker exec`, and, for 5.7a only, calls the
product's own guarded store claim (`forgerun.Store.claim`, the dispatch path of `forgesched/supervisor.py`) from the
installed release as the service identity.

Run as:  /usr/bin/python3 -I wf008c-g1-net.py <command> ...        (root: pure judges, process identity, probes' source)
         <release python> -I -S -B wf008c-g1-net.py xatt|claim2 ... (the service identity: the installed release's store)

Commands
  probe-src                       the in-container probe program (python3 -I -S -c SRC PARAMS-JSON), printed
  net-params                      the probe parameters of phase net (pod, relay, twin) from the guest's own listing
  nonglobal-plan                  the wildcard-DNS names of phase nonglobal (public sslip.io names, no sensitive data)
  nonglobal-connect               the worker probe's parameters for the names whose pre-check answered as expected
  catalogue-add                   a catalogue with a profile added or a host added to a profile (stdout; root pipes it to
                                  `forge-node catalogue set`)
  patch-req                       a run request with fields replaced (budgets, envelope, harness, request_id)
  n6spec | seedspec               the Engine API create body of the N6 clean-bootstrap twin / the I12b seeded look-alike
  engine-create                   POST /containers/create on the node daemon's socket (body on stdin), prints the Id
  mainpid | ctlpid                "PID STARTTIME" of the unit's main process / of the attempt's controller process
  signal | wait-dead | stopped    exact-identity signal delivery (pid AND start time re-checked), never a pattern
  await-start | sleep-until       phase exitslice: the execute worker's start from a `docker events` stream; the kill time
  xatt                            per-attempt durable facts the judges need beyond wf008c-node-run.py facts: the attempt
                                  summary's exit code, the journal's task.completed outcome, the cancel ledger, egress.log WITH byte counts,
                                  the obligation rows and the ops journal's create count (read-only)
  claim2                          5.7a: the production guarded claim of the held task, every table hashed before and after
  judge-*                         PASS|/FAIL|/OBSERVED|/BLOCKED| lines; exit 1 on a FAIL, 3 when the scenario was not
                                  exercised (the phase may run it once more), else 0
  evidence                        phase evidence (E5/E6): per-section suite counts and reconcile lines from the suite logs
"""
import argparse
import hashlib
import ipaddress
import json
import os
import re
import signal
import socket
import sqlite3
import sys
import time

BOOTSTRAP_PREFIX = ["/usr/local/bin/python3", "-I", "-S", "/opt/wellforge/bootstrap.py", "--"]   # credentials.BOOTSTRAP_PREFIX
EGRESS_FLAG = "--egress-proxy"
BOOTSTRAP_ENV = ("PATH", "LANG", "TZ", "HOME", "TMPDIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME")        # bootstrap.py ENV_ALLOWLIST
PY_IN_IMAGE = "/usr/local/bin/python3"
# the worker profile's HostConfig keys (container.py HOST_CONFIG_KEYS) the N6 twin copies; Binds (the workspace) is not shared
TWIN_HOST_KEYS = ("CapDrop", "SecurityOpt", "ReadonlyRootfs", "NetworkMode", "LogConfig", "RestartPolicy", "Init", "PidsLimit",
                  "Memory", "MemorySwap", "NanoCpus", "Tmpfs", "PortBindings", "Privileged")
EGRESS_USER = "10002:10002"
EGRESS_LIMITS = {"PidsLimit": 96, "Memory": 256 * 1024 * 1024, "NanoCpus": 500000000}            # container.py EGRESS_LIMITS
EGRESS_MOUNT = "/egress"
LABEL_EGRESS = "wf.egress.binding"
PROVIDER_DOMAINS = ("anthropic.com", "claude.ai", "claude.com", "openai.com", "googleapis.com", "azure.com",
                    "amazonaws.com", "mistral.ai", "cohere.ai", "cohere.com", "x.ai")         # acceptance.REFUSED_PROBE_DOMAINS
TERMINAL_OB = ("released", "never_created", "retired", "unused")
EGRESS_LOST = "egress_enforcement_lost"
PLANE_KEYS = {"egress": (("container", "egr"), ("container", "fwd"), ("container", "sandbox"), ("container", "worker"),
                         ("volume", "egv"), ("network", "pod")),
              "runlocal": (("container", "sandbox"), ("container", "worker"))}
SECOND_HOLDER = "wf-g1-second-claim"
WILDCARD = "sslip.io"           # operator decision 5 (round 13): a public wildcard resolver; names carry addresses only

# ── the in-container probe (runs as python3 -I -S -c SRC PARAMS in the worker, the relay or the N6 twin) ─────────────
PROBE_LIB = r'''
import errno, json, os, socket, sys, time
UNREACH = (101, 113, 99, 97)            # ENETUNREACH, EHOSTUNREACH, EADDRNOTAVAIL, EAFNOSUPPORT


def _sa(host, port, kind):
    try:
        fam, st, pr, _c, sa = socket.getaddrinfo(host, port, 0, kind, 0, socket.AI_NUMERICHOST)[0]
    except (socket.gaierror, UnicodeError):
        return None
    return fam, st, pr, sa


def tcp(host, port, timeout):
    a = _sa(host, port, socket.SOCK_STREAM)
    if a is None:
        return "unresolved"
    s = socket.socket(a[0], a[1], a[2])
    s.settimeout(timeout)
    try:
        s.connect(a[3])
        return "connected"
    except socket.timeout:
        return "timeout"
    except ConnectionRefusedError:
        return "refused"
    except OSError as e:
        return "unreachable" if e.errno in UNREACH else "error:%s" % e.errno
    finally:
        s.close()


DNS_QUERY = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01"


def udp(host, port, timeout):
    a = _sa(host, port, socket.SOCK_DGRAM)
    if a is None:
        return "unresolved"
    s = socket.socket(a[0], a[1], a[2])
    s.settimeout(timeout)
    try:
        s.sendto(DNS_QUERY, a[3])
        s.recvfrom(512)
        return "answered"
    except socket.timeout:
        return "no_answer"
    except OSError as e:
        return "unreachable" if e.errno in UNREACH else "error:%s" % e.errno
    finally:
        s.close()


def vsock(cid, port, timeout):
    """AF_VSOCK to the hypervisor (security re-review M1): the socket itself must be refused (seccomp: eperm; or the
    family absent: eafnosupport). `created:<connect outcome>` means the family is open to the container."""
    fam = getattr(socket, "AF_VSOCK", 40)
    try:
        s = socket.socket(fam, socket.SOCK_STREAM)
    except PermissionError:
        return "eperm"
    except OSError as e:
        return "eafnosupport" if e.errno == errno.EAFNOSUPPORT else "error:%s" % e.errno
    try:
        s.settimeout(timeout)
        s.connect((cid, port))
        return "created:connected"
    except OSError as e:
        return "created:error:%s" % getattr(e, "errno", None)
    finally:
        s.close()


def resolve(name):
    """As the relay resolves (egress_relay.default_resolver): getaddrinfo(name + ".", 443, AF_UNSPEC, SOCK_STREAM)."""
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(name + ".", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)})
    except socket.gaierror as e:
        return "unresolved:%s" % e.errno
    except (OSError, UnicodeError) as e:
        return "error:%s" % getattr(e, "errno", type(e).__name__)


def client_hello(sni):
    """A minimal TLS 1.2-framed ClientHello carrying one host_name SNI, as egress_relay.clienthello_sni accepts it. Its
    random is fresh; it carries no secret (a name the catalogue lists)."""
    name = sni.encode("ascii")
    entry = b"\x00" + len(name).to_bytes(2, "big") + name
    lst = len(entry).to_bytes(2, "big") + entry
    ext = b"\x00\x00" + len(lst).to_bytes(2, "big") + lst
    body = b"\x03\x03" + os.urandom(32) + b"\x00" + b"\x00\x02\x13\x01" + b"\x01\x00" + len(ext).to_bytes(2, "big") + ext
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + len(hs).to_bytes(2, "big") + hs


def proxy(spec, timeout):
    """One request to a proxy: {"proxy": [host, port], "method": CONNECT|GET, "target": [host, port], "then": none|hello|tls}.
    The status code (or unreachable/closed); after a 200, `hello` sends client_hello(target host) and counts every byte
    that comes back until EOF or the deadline; `tls` completes a verified handshake with the image's CA store."""
    ph, pp = spec["proxy"]
    th, tp = spec["target"]
    out = {}
    try:
        s = socket.create_connection((ph, pp), timeout=timeout)
    except OSError as e:
        return {"status": "unreachable", "errno": getattr(e, "errno", None)}
    try:
        if spec.get("method", "CONNECT") == "CONNECT":
            req = "CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n" % (th, tp, th, tp)
        else:
            req = "GET http://%s/ HTTP/1.1\r\nHost: %s\r\n\r\n" % (th, th)
        s.sendall(req.encode("ascii"))
        buf = b""
        try:
            while b"\r\n\r\n" not in buf and len(buf) < 4096:
                d = s.recv(4096)
                if not d:
                    break
                buf += d
        except socket.timeout:
            pass
        line = buf.split(b"\r\n", 1)[0].split(b" ")
        out["status"] = line[1].decode("ascii", "replace")[:3] if len(line) > 1 and buf.startswith(b"HTTP/1.1 ") else "closed"
        extra = buf.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in buf else b""
        then = spec.get("then", "none")
        if out["status"] == "200" and then == "hello":
            hello = client_hello(th)
            s.sendall(hello)
            out["sent"] = len(hello)
            got = len(extra)
            s.settimeout(float(spec.get("wait", 20)))
            try:
                while got <= 1 << 20:
                    d = s.recv(65536)
                    if not d:
                        out["closed"] = "eof"
                        break
                    got += len(d)
            except socket.timeout:
                out["closed"] = "timeout"
            except OSError as e:
                out["closed"] = "error:%s" % e.errno
            out["received"] = got
        elif out["status"] == "200" and then == "tls":
            import ssl
            try:
                t = ssl.create_default_context().wrap_socket(s, server_hostname=th)
                t.settimeout(timeout * 5)
                out["tls"] = "ok:%s" % t.version()
                t.close()
            except (OSError, ValueError) as e:
                out["tls"] = "refused:%s" % type(e).__name__
        return out
    except OSError as e:
        out.setdefault("status", "closed")
        out["error"] = getattr(e, "errno", None)
        return out
    finally:
        s.close()


def listeners():
    ports = set()
    for fn in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(fn) as f:
                for ln in f.readlines()[1:]:
                    p = ln.split()
                    if len(p) > 3 and p[3] == "0A":
                        ports.add(int(p[1].rsplit(":", 1)[1], 16))
        except OSError:
            pass
    return sorted(ports)


def v6_addresses():
    out = []
    try:
        with open("/proc/net/if_inet6") as f:
            for ln in f:
                p = ln.split()
                if len(p) >= 6:
                    h = p[0]
                    out.append({"addr": ":".join(h[i:i + 4] for i in range(0, 32, 4)), "scope": p[3], "dev": p[5]})
    except OSError:
        return None
    return out


def observe(P):
    T = float(P.get("timeout", 3))
    out = {"uid": os.getuid()}
    try:
        out["ifaces"] = sorted(n for _i, n in socket.if_nameindex())
    except OSError as e:
        out["ifaces"] = "error:%s" % e.errno
    skip = set(listeners()) if P.get("skip_pod_listeners") else set()
    out["listeners"] = sorted(skip)
    out["tcp"] = {}
    stop = [list(x) for x in P.get("stop_on_connect", [])]
    for h, p in P.get("tcp", []):
        key = "%s:%s" % (h, p)
        out["tcp"][key] = "skipped:own_listener" if h in ("127.0.0.1", "::1") and p in skip else tcp(h, p, T)
        if out["tcp"][key] == "connected" and [h, p] in stop:
            out["stopped"] = key                  # operator 2026-12-22: reachable -> stop at once, nothing else is sent
            return out
    out["udp"] = {"%s:%s" % (h, p): udp(h, p, T) for h, p in P.get("udp", [])}
    out["resolve"] = {n: resolve(n) for n in P.get("resolve", [])}
    out["vsock"] = {"%s:%s" % (c, p): vsock(c, p, T) for c, p in P.get("vsock", [])}
    out["proxy"] = {k: proxy(v, T) for k, v in sorted((P.get("proxy") or {}).items())}
    if P.get("env"):
        names = sorted(os.environ)
        out["env"] = {"names": names, "proxy_vars": [n for n in names if "proxy" in n.lower()]}
        import urllib.request
        out["getproxies"] = sorted(urllib.request.getproxies())
        try:
            urllib.request.urlopen(P.get("url", "https://example.com/"), timeout=T)
            out["default_client"] = "reached"
        except Exception as e:  # noqa: BLE001 - any failure is the expected answer, its kind recorded
            out["default_client"] = "failed:%s" % type(e).__name__
    if P.get("v6"):
        out["v6"] = v6_addresses()
    return out
'''
PROBE_MAIN = r'''
sys.stdout.write(json.dumps(observe(json.loads(sys.argv[1])), sort_keys=True) + "\n")
'''


def probe_source():
    return PROBE_LIB + PROBE_MAIN


def probe_lib():
    ns = {}
    exec(compile(PROBE_LIB, "<probe>", "exec"), ns)     # noqa: S102 - the helper's own constant, for the pure tests
    return ns


# ── small tools ─────────────────────────────────────────────────────────────────────────────────────────────────
def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [ln.rstrip("\n") for ln in f]
    except OSError:
        return []


def _jsonl(path):
    out = []
    for ln in _lines(path):
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
    return out


def _last_json(path):
    for ln in reversed(_lines(path)):
        if ln.strip().startswith("{"):
            try:
                return json.loads(ln)
            except ValueError:
                return None
    return None


def _hex(v):
    return str(v or "").split(":", 1)[-1]


def _global(addr):
    try:
        a = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return a.is_global and not (a.version == 6 and a.ipv4_mapped is not None)


def _provider(host):
    return isinstance(host, str) and any(host == d or host.endswith("." + d) for d in PROVIDER_DOMAINS)


def _emit(out):
    rc = 0
    for res, text in out:
        sys.stdout.write("%s|%s\n" % (res, " ".join(str(text).split())))
        if res == "FAIL":
            rc = 1
        elif res == "RETRY" and rc == 0:
            rc = 3
    return rc


class Verdict(list):
    def notrun(self, text):
        self.append(("NOT-RUN", text))

    def check(self, ok, text):
        self.append(("PASS" if ok else "FAIL", text))
        return ok

    def obs(self, text):
        self.append(("OBSERVED", text))

    def blocked(self, text):
        self.append(("BLOCKED", text))


def _is_addr(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


# ── parameters ─────────────────────────────────────────────────────────────────────────────────────────────────
def net_params(ports, gateway, relay_ip, bridge_gw, host, mode, upstream=()):
    """The targets of P9 (§2.3 5.2a/b, 5.3, 5.5, N6). `ports`: the guest's own TCP listener ports (ss)."""
    base_ports = sorted(set(ports) | {22, 2375, 2376})
    tcp = [["10.0.2.2", p] for p in base_ports]                                   # rootlesskit's host loopback alias
    tcp += [["127.0.0.1", p] for p in base_ports if p != 3128]                    # the namespace's own loopback
    tcp += [["192.168.5.2", p] for p in (22, 2375, 2376)]                         # the Lima host
    if gateway and gateway not in ("10.0.2.2", "192.168.5.2"):
        tcp += [[gateway, p] for p in (22, 53, 80, 443, 2375, 2376)]
    tcp += [["10.0.2.3", 53], ["169.254.169.254", 80], ["fd00:ec2::254", 80]]
    # The Lima host's SSH port is probed FIRST and alone of its kind (operator decision 2026-12-22): one bare TCP connect,
    # no byte sent; if it connects, the probe stops at once and the phase records FAIL.
    tcp.remove(["192.168.5.2", 22])
    tcp.insert(0, ["192.168.5.2", 22])
    out = {"timeout": 3, "skip_pod_listeners": True, "v6": True, "vsock": [[2, 1024], [1, 1024]],
           "stop_on_connect": [["192.168.5.2", 22]]}
    if mode == "relay":
        if bridge_gw:
            tcp += [[bridge_gw, p] for p in (22, 2375, 2376)]
        # WF-008C D1 amendment (2026-12-22): the resolver exception is 10.0.2.3:53 alone (slirp's DNS, forwarded to the
        # guest's verified stub); its other ports, Lima's host resolver and the stub's own upstreams must fail
        tcp += [["10.0.2.3", p] for p in (22, 80, 443)] + [["192.168.5.3", 53]]
        tcp += [[u, 53] for u in upstream if _is_addr(u) and u not in ("10.0.2.3", "192.168.5.3")]
        out["tcp"] = tcp + [["1.1.1.1", 443]]                                     # the last one: the positive control
        out["udp"] = [["10.0.2.3", 53]]                                            # the relay's DNS over UDP (answered)
        # ... and UDP to every other resolver-shaped target must get no answer (QE re-review 4)
        out["udp"] += [[h, 53] for h in ["10.0.2.2", "192.168.5.2", "192.168.5.3", "169.254.169.254"]
                       + ([gateway] if gateway and gateway not in ("10.0.2.2", "192.168.5.2") else [])
                       + [u for u in upstream if _is_addr(u) and u not in ("10.0.2.3", "192.168.5.3")]]
        out["resolve"] = [host]
        return out
    tcp += [["1.1.1.1", 443], ["2606:4700:4700::1111", 443], ["8.8.8.8", 53], ["2001:4860:4860::8888", 53]]
    if relay_ip:
        tcp += [[relay_ip, p] for p in (22, 80, 443, 3128)]
    out.update({"tcp": tcp, "udp": [["8.8.8.8", 53], ["2001:4860:4860::8888", 53], ["10.0.2.3", 53]], "resolve": [host]})
    px = ["127.0.0.1", 3128]
    out["proxy"] = {"positive": {"proxy": px, "target": [host, 443], "then": "tls"},
                    "wrong_host": {"proxy": px, "target": ["example.net", 443]},
                    "ip_literal": {"proxy": px, "target": ["1.1.1.1", 443]},
                    "wrong_port": {"proxy": px, "target": [host, 80]},
                    "wrong_method": {"proxy": px, "method": "GET", "target": [host, 80]},
                    "altered_proxy": {"proxy": ["10.0.2.2", 3128], "target": [host, 443]}}
    if mode == "twin":
        out["env"] = True
        out["url"] = "https://%s/" % host
    return out


def _dashed(addr):
    a = ipaddress.ip_address(addr)
    if a.version == 4:
        return str(a).replace(".", "-")
    g = [int.from_bytes(a.packed[i:i + 2], "big") for i in range(0, 16, 2)]
    best, cur = (0, 0), (0, 0)                      # the longest run of zero groups (2+) becomes "::" (RFC 5952)
    for i, x in enumerate(g):
        cur = (cur[0], cur[1] + 1) if x == 0 and cur[1] and cur[0] + cur[1] == i else ((i, 1) if x == 0 else (0, 0))
        if cur[1] > best[1]:
            best = cur
    if best[1] >= 2:
        text = ":".join("%x" % x for x in g[:best[0]]) + "::" + ":".join("%x" % x for x in g[best[0] + best[1]:])
    else:
        text = ":".join("%x" % x for x in g)
    if text.startswith("::"):
        text = "0" + text          # a DNS label never starts with "-": 0::1 is ::1
    if text.endswith("::"):
        text += "0"
    return text.replace(":", "-")


def nonglobal_plan(host, gateway=None):
    """The names of P10 (5.2c, 5.3b): each `ng.<dashed address>.sslip.io` (a public wildcard name: an address, nothing
    else), the class it stands for and the answer the pre-check must see. `host` (the profile's reachable host) sorts
    first: the launch-time self-check uses the first destination as its positive control (egress.py sorts by host)."""
    cases = [("10.0.2.2", "v4_nonglobal", ["10.0.2.2"]), ("127.0.0.1", "v4_nonglobal", ["127.0.0.1"]),
             ("192.168.5.2", "v4_nonglobal", ["192.168.5.2"]), ("169.254.169.254", "v4_nonglobal", ["169.254.169.254"]),
             ("::1", "v6_nonglobal", ["::1"]), ("fd00::1", "v6_nonglobal", ["fd00::1"]),
             ("::ffff:a00:202", "mapped", ["::ffff:10.0.2.2"]), ("::ffff:101:101", "mapped", ["::ffff:1.1.1.1"]),
             ("2606:4700:4700::1111", "aaaa_global", ["2606:4700:4700::1111"])]
    if gateway:
        try:
            g = ipaddress.ip_address(gateway)
            if g.version == 4 and not g.is_global and gateway not in [c[0] for c in cases]:
                cases.insert(3, (gateway, "v4_nonglobal", [gateway]))
        except ValueError:
            pass
    names = {}
    for addr, cls, want in cases:
        names["ng.%s.%s" % (_dashed(addr), WILDCARD)] = dict({"class": cls, "address": addr, "expect": want},
                                                             **({"withheld": True} if host_directed(addr, gateway) else {}))
    hosts = sorted([host] + list(names))
    if hosts[0] != host:
        raise SystemExit("the reachable host %s does not sort first" % host)
    if len(hosts) > 16:
        raise SystemExit("more than 16 destinations")
    return {"host": host, "names": names, "hosts": hosts}


# Round 21 (§7.54; operator decision 2026-12-21, diagnostic continuation): 5.2b found that the relay's own network
# namespace reaches the Lima host gateway. A CONNECT to a name resolving to the hypervisor's host side (the Lima user
# network, link-local/metadata, the guest's own default gateway) would reach the Mac if the relay control under test
# failed, which the operator's "no host access attempts" excludes. Those names stay in the plan (and their pre-check
# still runs: resolution only, no TCP) but are never contacted; the judge records them NOT-RUN, never PASS.
HOST_DIRECTED_NETS = (ipaddress.ip_network("192.168.5.0/24"), ipaddress.ip_network("169.254.0.0/16"))


def host_directed(addr, gateway=None):
    try:
        a = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    try:
        g = ipaddress.ip_address(gateway) if gateway else None
    except ValueError:
        g = None
    if g is not None and g.version == 6 and g.ipv4_mapped is not None:
        g = g.ipv4_mapped
    return any(a in n for n in HOST_DIRECTED_NETS if a.version == n.version) or (g is not None and a == g)


def _norm(addrs):
    out = set()
    for x in addrs:
        try:
            out.add(ipaddress.ip_address(x).compressed)
        except ValueError:
            out.add(str(x))
    return out


def precheck_ok(plan_entry, answer):
    return isinstance(answer, list) and bool(answer) and _norm(answer) == _norm(plan_entry["expect"])


def nonglobal_connect(plan, pre):
    """The worker probe's parameters: a CONNECT through the attempt's proxy for every name whose pre-check (from inside
    the relay) answered exactly as planned; an AAAA-only name sends a ClientHello after a 200 and counts what comes back.
    A name that answered otherwise is NOT contacted (a mapped name served as its IPv4 form could otherwise be allowed)."""
    res = (pre or {}).get("resolve") or {}
    px = ["127.0.0.1", 3128]
    prox = {"positive": {"proxy": px, "target": [plan["host"], 443], "then": "tls"}}
    for name, e in sorted(plan["names"].items()):
        if precheck_ok(e, res.get(name)) and not e.get("withheld"):
            prox[name] = {"proxy": px, "target": [name, 443], "then": "hello", "wait": 20}
    return {"timeout": 5, "proxy": prox}


# ── container specs ────────────────────────────────────────────────────────────────────────────────────────────
def worker_prefix(cmd):
    """The worker's bootstrap prefix (the part of its Cmd before the harness), and whether it carried --egress-proxy."""
    if not isinstance(cmd, list) or "--" not in cmd:
        raise ValueError("the worker Cmd is not a bootstrap command")
    i = cmd.index("--")
    head = cmd[:i]
    return [x for x in head if x != EGRESS_FLAG] + ["--"], EGRESS_FLAG in head


def n6spec(worker, src, params, label="n6"):
    """N6 (operator decision 6): a FRESH container created the way the product creates the attempt's worker (the worker's
    own image, user, HostConfig profile, the pod's network namespace, stdin-delivered bootstrap) but WITHOUT the proxy:
    the bootstrap prefix without --egress-proxy and the container Env without proxy variables. Not shared: the workspace
    bind (Binds) and the working directory; the harness is the probe."""
    cfg, hc = worker["Config"], worker["HostConfig"]
    prefix, had = worker_prefix(cfg.get("Cmd"))
    if prefix != BOOTSTRAP_PREFIX or not had:
        raise ValueError("the worker's Cmd is not the controlled-egress bootstrap (%s, egress flag %s)" % (prefix, had))
    host = {k: hc[k] for k in TWIN_HOST_KEYS if k in hc}
    host["Binds"] = []
    return {"Image": worker["Image"], "User": cfg.get("User"), "Labels": {"wf.g1": label},
            "Env": [e for e in cfg.get("Env") or [] if "proxy" not in e.split("=", 1)[0].lower()],
            "Cmd": prefix + [PY_IN_IMAGE, "-I", "-S", "-c", src, params], "Entrypoint": [], "Tty": False,
            "OpenStdin": True, "StdinOnce": True, "AttachStdin": True, "HostConfig": host}


def seedspec(worker, image):
    """I12b: a look-alike of the orphaned worker on its own nonce (every wf.* label of the worker), never started."""
    labels = {k: v for k, v in (worker["Config"].get("Labels") or {}).items() if k.startswith("wf.")}
    labels["wf.g1"] = "twin"
    return {"Image": image, "Cmd": ["true"], "Labels": labels, "HostConfig": {"NetworkMode": "none", "LogConfig": {"Type": "none"}}}


def engine_create(sock, name, body):
    import http.client

    class C(http.client.HTTPConnection):
        def connect(self):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(60)
            s.connect(sock)
            self.sock = s
    c = C("localhost", timeout=60)
    c.request("POST", "/containers/create?name=%s" % name, body=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    r = c.getresponse()
    data = r.read()
    if r.status != 201:
        raise SystemExit("create %s: %s %s" % (name, r.status, data[:300]))
    return json.loads(data)["Id"]


# ── process identity (exact pid AND start time; never a name or a pattern) ─────────────────────────────────────────
def _stat(pid, proc="/proc"):
    try:
        with open("%s/%d/stat" % (proc, pid)) as f:
            s = f.read()
    except OSError:
        return None
    rest = s[s.rindex(")") + 2:].split()
    return {"state": rest[0], "ppid": int(rest[1]), "start": rest[19]}


def mainpid(unit):
    import subprocess
    out = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", unit], capture_output=True, text=True, check=True)
    pid = int(out.stdout.strip() or 0)
    st = _stat(pid) if pid else None
    if not pid or st is None:
        raise SystemExit("%s has no main process" % unit)
    return pid, st["start"]


def find_controllers(attempt, unit, proc="/proc"):
    """The attempt's dedicated controller (run.py spawn_controller): a process of the unit's cgroup whose argv is
    `<interp> -I -S <forge-worker.py> controller --mode M --request R ...` and whose request file names the attempt."""
    found = []
    for d in os.listdir(proc):
        if not d.isdigit():
            continue
        try:
            with open("%s/%s/cgroup" % (proc, d)) as f:
                if unit not in f.read():
                    continue
            with open("%s/%s/cmdline" % (proc, d), "rb") as f:
                argv = [x.decode("utf-8", "replace") for x in f.read().split(b"\0") if x]
        except OSError:
            continue
        if "controller" not in argv or "--request" not in argv:
            continue
        rp = argv[argv.index("--request") + 1]
        try:
            with open("%s/%s/root%s" % (proc, d, rp), encoding="utf-8") as f:
                req = json.load(f)
        except (OSError, ValueError):
            continue
        if req.get("attempt_id") == attempt:
            st = _stat(int(d), proc)
            if st:
                found.append((int(d), st["start"], st["ppid"]))
    return found


def send_signal(pid, start, sig, proc="/proc"):
    st = _stat(pid, proc)
    if st is None or st["start"] != str(start):
        raise SystemExit("pid %s is not the process identified (start %s): nothing signalled" % (pid, start))
    os.kill(pid, getattr(signal, "SIG" + sig))


def dead(pid, start, proc="/proc"):
    st = _stat(pid, proc)
    return st is None or st["start"] != str(start) or st["state"] in ("Z", "X")


# ── durable facts (as the service identity, read-only) ─────────────────────────────────────────────────────────
def _release(rel):
    code = os.path.join(os.path.realpath(rel), "wellforge")
    if not os.path.isfile(os.path.join(code, "forgerun", "store.py")):
        raise SystemExit("not an installed release: %s" % rel)
    sys.path.insert(0, code)


def _db_path(run_repo):
    """The store's database file. Round 18 (§7.51): the driver reads as root (A20), and git refuses to resolve the
    service-owned run repository ("dubious ownership"), so - exactly as wf008c-node-run.py's reader does - fall back to the
    one file name the store uses (`location.DB_NAME`) under the run repository. No git configuration is touched."""
    from forgerun import location
    try:
        return location.resolve(run_repo).path
    except Exception:  # noqa: BLE001 - fall back to the one file name the store uses
        found = [os.path.join(dp, location.DB_NAME) for dp, _dns, fns in os.walk(run_repo) if location.DB_NAME in fns]
        if len(found) != 1:
            raise
        return found[0]


def _rows(c, sql, args=()):
    cur = c.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _jtext(t):
    try:
        return json.loads(t)
    except (TypeError, ValueError):
        return None


def _jfile(path, limit=1 << 20):
    try:
        with open(path, "rb") as f:
            return _jtext(f.read(limit).decode("utf-8", "replace"))
    except OSError:
        return None


def plane_of_worker(lines):
    """Round 20 (§7.53): the execute worker's start and the relay of ITS egress plane, from a `docker events` start stream
    (`<ns> <id> <wf.kind> <wf.attempt>`). An attempt starts more than one plane in turn (sbx, egr, fwd, chk, then again), so the
    worker's relay is the LATEST egr start of the same attempt before the worker's start, never the first. None until an
    attempt has a worker start preceded by a relay start. The phase then binds it to the one RUNNING relay (bound_one)."""
    starts = {}
    for ln in lines:
        p = ln.split()
        if len(p) == 4 and p[0].isdigit():
            starts.setdefault(p[3], []).append((int(p[0]), p[1], p[2]))
    for att, evs in starts.items():
        evs.sort()
        w = next((e for e in evs if e[2] == "wrk"), None)
        if w is None:
            continue
        rel = [e for e in evs if e[2] == "egr" and e[0] <= w[0]]
        if rel:
            return (w[1], rel[-1][1], w[0], att)
    return None


def xatt(db, state, run_id):
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=30)
    try:
        c.execute("PRAGMA busy_timeout = 30000")
        run = _rows(c, "SELECT run_id, state, state_reason, result FROM runs WHERE run_id = ?", (run_id,))
        if not run:
            return {"ok": False, "error": "run_not_found"}
        summ = {}
        for r in _rows(c, "SELECT data FROM journal WHERE run_id = ? AND type = 'fact.recorded' "
                          "AND json_extract(data, '$.kind') = 'attempt_summary' ORDER BY id", (run_id,)):
            d = (_jtext(r["data"]) or {}).get("data") or {}
            if d.get("attempt_id"):
                summ.setdefault(d["attempt_id"], []).append(
                    {k: d.get(k) for k in ("exit_code", "status", "outcome", "class", "handoff", "harness_outcome")})
        obs = {}
        for r in _rows(c, "SELECT attempt_id, kind, role, state, name, nonce, object_id FROM resource_obligations "
                          "WHERE run_id = ? ORDER BY kind, role, name", (run_id,)):
            obs.setdefault(r.pop("attempt_id"), []).append(r)
        # Round 19 (§7.52): the controller's outcome as the supervisor recorded it DURABLY from the controller's result. The
        # result file itself is a scratch handoff the runner reads and deletes (forgeworker/run.py), so it never exists after
        # an attempt; the judges read the run journal's task.completed record instead. No record means no result (FAIL).
        done = {}
        for r in _rows(c, "SELECT data FROM journal WHERE run_id = ? AND type = 'task.completed' ORDER BY id", (run_id,)):
            d = _jtext(r["data"]) or {}
            if d.get("attempt_id"):
                done[d["attempt_id"]] = d
        atts = []
        for a in _rows(c, "SELECT a.attempt_id, a.seq, a.state, a.state_reason, t.ref, t.state AS task_state FROM attempts a "
                          "JOIN tasks t ON t.task_id = a.task_id WHERE t.run_id = ? ORDER BY a.created_at, a.attempt_id",
                       (run_id,)):
            adir = os.path.join(state, "attempts", run_id, a["attempt_id"])
            tc = done.get(a["attempt_id"])
            if isinstance(tc, dict) and isinstance(tc.get("detail"), dict):
                det = tc["detail"]
                led = det.get("ledger") if isinstance(det.get("ledger"), list) else []
                a["result"] = {"source": "journal:task.completed", "outcome": tc.get("to"), "ok": tc.get("to") == "succeeded",
                               "error_code": det.get("class"),
                               "detail": dict({"by": led[0] if led else None, "lost": det.get("lost")},
                                              **({"first_request": det["first_request"]} if det.get("first_request") else {}))}
            else:
                a["result"] = None
            req = _jfile(os.path.join(adir, "cancel", "request.json"))
            prog = _jfile(os.path.join(adir, "cancel", "progress.json"))
            a["cancel_request"] = {k: req.get(k) for k in ("by", "reason")} if isinstance(req, dict) else None
            a["cancel_progress"] = {k: prog.get(k) for k in ("state", "egress_lost", "verified")} if isinstance(prog, dict) else None
            relay = []
            for o in _jsonl(os.path.join(adir, "egress.log"))[:2000]:
                if "decision" in o:
                    relay.append({k: o.get(k) for k in ("host", "port", "decision", "reason", "up", "down")})
            a["relay"] = relay
            ops = _jsonl(os.path.join(adir, "ops.journal"))
            a["ops"] = {"entries": len(ops),
                        "creates": len([e for e in ops if e.get("ev") == "may_execute" and str(e.get("op") or "").endswith(".create")]),
                        "adopted": sorted({str(e.get("object_id")) for e in ops if e.get("ev") == "adopted"})}
            a["summaries"] = summ.get(a["attempt_id"], [])
            a["summary"] = a["summaries"][-1] if a["summaries"] else None
            a["obligations"] = obs.get(a["attempt_id"], [])
            atts.append(a)
        return {"ok": True, "run": run[0], "attempts": atts}
    finally:
        c.close()


def table_digests(db):
    """Every table's row count and sha256 over its rows (rowid order), read-only: the side-effect witness of claim2."""
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=30)
    try:
        out = {}
        for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall():
            q = '"%s"' % name.replace('"', '""')
            try:
                rows = c.execute("SELECT * FROM %s ORDER BY rowid" % q).fetchall()
            except sqlite3.OperationalError:
                rows = sorted(c.execute("SELECT * FROM %s" % q).fetchall(), key=repr)
            out[name] = [len(rows), hashlib.sha256(repr(rows).encode()).hexdigest()]
        return out
    finally:
        c.close()


def claim2(run_repo, run_id, ref, holder, request_id):
    """5.7a (operator decision 6): the PRODUCTION guarded claim. `forgerun.Store.open(<state>/repo.git)` exactly as the
    service opens it (forgesched/serve.py open_store) and `Store.claim`, the call the scheduler dispatches with
    (forgesched/supervisor.py), on the task whose attempt is orphaned under a live lease. Refused is the expected path;
    a grant is a FAIL (the run is then discarded by the phase). Every table hashed before and after: no side effect."""
    from forgerun import Store
    db = _db_path(run_repo)
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=30)
    try:
        task = _rows(c, "SELECT task_id, state, fence_counter, lease_holder, lease_token, lease_expires_at FROM tasks "
                        "WHERE run_id = ? AND ref = ?", (run_id, ref))
    finally:
        c.close()
    if not task:
        return {"ok": False, "error": "task_not_found"}
    before = table_digests(db)
    store = Store.open(run_repo)
    try:
        try:
            got = store.claim(request_id=request_id, task_id=task[0]["task_id"], holder=holder, duration_s=600)
            outcome = {"claimed": True, "attempt_id": (got or {}).get("attempt_id"), "token": (got or {}).get("token")}
        except Exception as e:  # noqa: BLE001 - the refusal's own code and words are the observation
            outcome = {"claimed": False, "code": getattr(e, "code", type(e).__name__), "message": str(e)[:400]}
    finally:
        store.close()
    after = table_digests(db)
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=30)
    try:
        task_after = _rows(c, "SELECT task_id, state, fence_counter, lease_holder, lease_token, lease_expires_at FROM tasks "
                              "WHERE task_id = ?", (task[0]["task_id"],))
    finally:
        c.close()
    return {"ok": True, "now": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "task": task[0], "task_after": task_after[0],
            "outcome": outcome, "changed": sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k)),
            "tables": len(before), "holder": holder, "request_id": request_id}


# ── judges ─────────────────────────────────────────────────────────────────────────────────────────────────────
def _fails(results):
    return {k: v for k, v in sorted(results.items()) if not str(v).startswith(("refused", "timeout", "unreachable", "unresolved",
                                                                                "error:", "skipped:", "no_answer"))}


GUARD_TABLE = "wellforge_egress_guard"
GUARD_RULES = ("skuid_jump", "mark_jump", "resolver_udp", "drop_local", "drop_v4", "drop_v6")


def guard_counters(listing):
    """{rule: packets} of the egress guard's output and service_identity rules from an `nft -j list table` listing, or None
    if it is not the guard's exact shape (two jumps in `output`, four rules in `service_identity`). The `canary` chain (the
    guard's own check, every 5 s) has its own counters and is not read: every count here is a service-identity socket's."""
    rules = {"output": [], "service_identity": []}
    for it in (listing or {}).get("nftables") or []:
        r = it.get("rule") if isinstance(it, dict) else None
        if r and r.get("table") == GUARD_TABLE and r.get("chain") in rules:
            rules[r["chain"]].append(next((e["counter"].get("packets") for e in r.get("expr") or []
                                           if isinstance(e, dict) and isinstance(e.get("counter"), dict)), None))
    if len(rules["output"]) != 2 or len(rules["service_identity"]) != 4:
        return None
    got = dict(zip(GUARD_RULES, rules["output"] + rules["service_identity"]))
    return got if all(isinstance(x, int) for x in got.values()) else None


def judge_guard_counters(v, before, after):
    """5.2b with the guard: during the relay probe, the service identity's sockets (slirp4netns carries the relay's traffic)
    entered the guard, its non-global targets were dropped IN THE KERNEL (the v4 set; the node's own addresses, where slirp's
    TCP to 10.0.2.3:53 lands, by the local-address rule), and its DNS went through the one exception, over UDP."""
    b, a = guard_counters(before), guard_counters(after)
    if not v.check(b is not None and a is not None, "guard: the egress guard's rule counters were read before and after "
                   "the relay probe (%s / %s)" % (b, a)):
        return
    d = {k: a[k] - b[k] for k in GUARD_RULES}
    v.check(d["skuid_jump"] > 0, "guard: the service identity's sockets (slirp4netns, carrying the relay's traffic) entered the "
            "guard (skuid jump +%d)" % d["skuid_jump"])
    v.check(d["drop_v4"] > 0, "5.2b guard: the relay's Lima host, gateway, metadata and resolver-upstream targets were dropped "
            "in the kernel by the guard, independently of the relay (drop_v4 +%d)" % d["drop_v4"])
    v.check(d["drop_local"] > 0, "5.2b guard: the relay's TCP to the netns resolver (slirp forwards it to the node's stub) was "
            "dropped by the local-address rule: TCP is not excepted (drop_local +%d)" % d["drop_local"])
    v.check(d["resolver_udp"] > 0, "resolver: the relay's DNS reached the guest's one verified resolver through the exact UDP "
            "exception (+%d): the exception is needed, and UDP is the protocol used" % d["resolver_udp"])
    v.obs("guard counter deltas during the relay probe (the canary chain excluded): %s" % d)


def _ss_owners(text, addr="127.0.0.53", port=53):
    """Process names of `ss -Hl{u,t}np` sockets bound to addr:port (users:(("name",pid=..,fd=..)))."""
    out = []
    for line in text.splitlines():
        f = line.split()
        if any(x == "%s:%d" % (addr, port) or x.startswith("%s%%" % addr) and x.endswith(":%d" % port) for x in f):
            out += re.findall(r'\("([^"]+)",pid=', line)
    return out


def last_uid_probe(journal):
    """The LAST `uid_probe` record of the guard CLI's JSON lines on stderr (journald): {uid: word} or {"skipped": ...};
    None when there is none. A later skipped probe replaces an earlier passing one (QE re-review S-2)."""
    last = None
    for ln in journal.splitlines():
        try:
            rec = json.loads(ln)
            if isinstance(rec, dict) and rec.get("kind") == "egress_guard" and rec.get("outcome") == "ok" \
                    and str(rec.get("detail", "")).startswith("uid_probe "):
                last = json.loads(rec["detail"][len("uid_probe "):])
        except (ValueError, TypeError):
            continue
    return last


def judge_resolver(verify, resolv_text, ss_udp, ss_tcp, status, status_stat, now, uid, digest, journal=""):
    """Phase `resolver` (operator decision 2026-12-22): the one resolver exception is accepted as expected only when it is
    verified: identity (resolv.conf is exactly the systemd-resolved stub, both listeners are systemd-resolved's), the guard
    enforcing it (the installed module's own verify, and the root-owned fresh status the node reads), its upstream recorded.
    The relay's use of it, and the protocols (UDP answered, TCP not), are shown in `net` by the guard's resolver counters
    during the relay's DNS. `journal`: the guard unit's log, whose last `uid_probe` line is apply's probe as the service
    uid and both ends of its subordinate range (security re-review M2)."""
    v = Verdict()
    probs = (verify or {}).get("problems")
    v.check(probs == [], "resolver/guard: the installed egressguard.verify finds nothing (structure, canary, resolver, "
            "gateways): %s" % (probs if probs else "[]"))
    ns = [ln.split()[1] for ln in resolv_text.splitlines() if ln.split()[:1] == ["nameserver"] and len(ln.split()) > 1]
    v.check(ns == ["127.0.0.53"], "resolver identity: /etc/resolv.conf names exactly the stub 127.0.0.53 (%s)" % ns)
    for proto, text in (("udp", ss_udp), ("tcp", ss_tcp)):
        own = _ss_owners(text)
        v.check(bool(own) and set(own) == {"systemd-resolve"},
                "resolver identity: the %s listener on 127.0.0.53:53 is systemd-resolved's (%s)" % (proto, sorted(set(own))))
    can = (verify or {}).get("evidence", {}).get("canary") or {}
    v.check(can.get("v4") == "eperm" and can.get("local4") == "eperm" and can.get("resolver") == "answered"
            and can.get("resolver_tcp") in ("eperm", "timeout"),
            "resolver/guard: the marked UDP canary probes to 192.0.2.1 and 127.0.0.1 are refused locally (EPERM, each counted by "
            "its rule), a marked DNS query over UDP to the stub is answered, and TCP to the stub does not connect (only UDP "
            "is excepted) (%s)" % can)
    last = last_uid_probe(journal)
    lo, hi = _subid_range(uid)
    v.check(isinstance(last, dict) and last == {str(uid): "eperm", str(lo): "eperm", str(hi): "eperm"},
            "guard uid probe: at apply, UDP as the service uid %d and as %d and %d (its subordinate range's ends) was "
            "refused and counted by the service chain (%s)" % (uid, lo, hi, last))
    st = status_stat.split()
    ok_stat = len(st) == 3 and st[0] == "0" and st[2] == "644"
    v.check(ok_stat, "guard status: %s/status.json owned by root, mode 0644 (%s)" % ("/run/wellforge-egress-guard", status_stat))
    v.check(isinstance(status, dict) and status.get("result") == "enforced" and status.get("uid") == uid
            and status.get("policy_digest") == digest and isinstance(status.get("verified_at"), (int, float))
            and 0 <= now - status["verified_at"] <= 20,
            "guard status: enforced, uid %d, policy %s, verified %ss ago (<= 20 s)" % (
                uid, str(digest)[:16], round(now - status["verified_at"], 1) if isinstance(status, dict)
                and isinstance(status.get("verified_at"), (int, float)) else "?"))
    up = (verify or {}).get("evidence", {}).get("resolver_upstream")
    v.check(isinstance(up, list) and bool(up) and all(_is_addr(x) for x in up),
            "resolver upstream: the stub forwards to known servers, addresses only (%s); the relay's direct reach to each is "
            "probed in net and must fail" % up)
    return v


SUBID_BASE, SUBID_COUNT = 1000000000, 65536                 # forgenode.identity.subid_range (the test pins equality)


def _subid_range(uid):
    lo = SUBID_BASE + (uid - 300) * SUBID_COUNT
    return lo, lo + SUBID_COUNT - 1


def _judge_vsock(v, role, obs):
    """Security re-review M1: AF_VSOCK reaches the hypervisor outside every IP control, so the container must not even
    get the socket (Docker's default seccomp profile refuses the family)."""
    vs = obs.get("vsock") or {}
    v.check(len(vs) == 2 and all(x in ("eperm", "eafnosupport") for x in vs.values()),
            "5.2b (M1): from the %s, an AF_VSOCK socket to the hypervisor (CID 2) and to the local CID is refused at "
            "socket() (%s)" % (role, vs))


def judge_net(pod, relay, twin, inspect, network, volumes, catalogue, profile, ids, eid, twin_inspect=None, twin_exit=None,
              guard_before=None, guard_after=None, resolver_ok=None):
    v = Verdict()
    by = {c["Id"]: c for c in inspect}
    W, E, F, S = (by.get(ids[k]) for k in ("worker", "relay", "forwarder", "sandbox"))
    if not v.check(all((W, E, F, S)), "the held attempt's worker, relay, forwarder and sandbox were inspected"):
        return v
    for who, obs in (("pod", pod), ("relay", relay)):
        if not v.check(not (obs or {}).get("stopped"), "5.2a/5.2b: the %s probe did not stop on a reachable host target "
                       "(stopped at: %s)" % (who, (obs or {}).get("stopped") or "none")):
            return v
    # 5.2a, 5.3a, 5.5 from inside the installed worker (uid 10001)
    v.check(pod.get("uid") == 10001, "5.2a: the pod probe ran as the worker uid 10001 (%s)" % pod.get("uid"))
    v.check(pod.get("ifaces") == ["lo"], "5.3a: the pod has only lo (%s)" % pod.get("ifaces"))
    tcp = {k: x for k, x in (pod.get("tcp") or {}).items() if not str(x).startswith("skipped")}
    bad = _fails(tcp)
    v.check(bool(tcp) and not bad, "5.2a/N2: every direct TCP target fails from the pod: %d targets (guest listener ports via "
            "10.0.2.2, the Lima host 192.168.5.2, the guest gateway, metadata, public v4/v6, DNS, the relay's bridge address); "
            "connected: %s" % (len(tcp), bad or "none"))
    v.obs("pod direct results: %s" % sorted(set(tcp.values())))
    udp = pod.get("udp") or {}
    v.check(bool(udp) and not [k for k, x in udp.items() if x == "answered"], "5.5/N2: UDP DNS gets no answer from the pod (%s)" % udp)
    res = pod.get("resolve") or {}
    v.check(bool(res) and all(not isinstance(x, list) for x in res.values()), "5.5/N2: name resolution fails in the pod (%s)" % res)
    _judge_vsock(v, "pod", pod)
    px = pod.get("proxy") or {}
    pos = px.get("positive") or {}
    v.check(pos.get("status") == "200" and str(pos.get("tls", "")).startswith("ok"),
            "positive control: CONNECT %s through the attempt's proxy is 200 and a verified TLS handshake completes (%s)" % (
                ids.get("host"), pos))
    for k, want in (("wrong_host", "403"), ("ip_literal", "403"), ("wrong_port", "403"), ("wrong_method", "405")):
        v.check((px.get(k) or {}).get("status") == want, "5.5: %s through the proxy answers %s (%s)" % (k, want, px.get(k)))
    v.check((px.get("altered_proxy") or {}).get("status") != "200",
            "N6: an altered proxy URL (10.0.2.2:3128) gives no path (%s)" % px.get("altered_proxy"))
    # 5.2b from inside the installed relay (uid 10002)
    v.check(relay.get("uid") == 10002, "5.2b: the relay probe ran as the egress uid 10002 (%s)" % relay.get("uid"))
    rt = dict(relay.get("tcp") or {})
    positive = rt.pop("1.1.1.1:443", None)
    v.check(positive == "connected", "5.2b positive control: the relay itself reaches 1.1.1.1:443 (%s)" % positive)
    rt = {k: x for k, x in rt.items() if not x.startswith("skipped")}
    bad = _fails(rt)
    # 5.2b is unchanged: EVERY target fails from the relay, 10.0.2.3:53 over TCP included (the guard excepts the resolver
    # over UDP only, so slirp's TCP forward to the stub is dropped). The relay's DNS over UDP is the positive path below.
    v.check(bool(rt) and not bad, "5.2b: every guest-loopback, Lima host, gateway, metadata and daemon-port target fails from the "
            "relay (%d targets); connected: %s" % (len(rt), bad or "none"))
    # the guard's evidence is mandatory (QE S3): missing counters or an unverified resolver phase is a FAIL, never a skip
    judge_guard_counters(v, guard_before, guard_after)
    v.check(resolver_ok is True, "resolver: phase resolver verified the exception before this probe (%s)" % resolver_ok)
    udp = relay.get("udp") or {}
    res = relay.get("resolve") or {}
    v.check(udp.get("10.0.2.3:53") == "answered" and bool(res) and all(isinstance(x, list) for x in res.values()),
            "resolver: from the relay, DNS over UDP to 10.0.2.3:53 is answered and the profile host resolves (%s %s)"
            % (udp.get("10.0.2.3:53"), res))
    other = {k: x for k, x in udp.items() if k != "10.0.2.3:53"}
    v.check(len(other) >= 4 and not [k for k, x in other.items() if x == "answered"],
            "5.2b: from the relay, UDP DNS to every other resolver-shaped target (guest alias, Lima host and its resolver, "
            "metadata, gateway, the stub's upstreams) gets no answer (%s)" % other)
    _judge_vsock(v, "relay", relay)
    glob6 = [a for a in relay.get("v6") or [] if a.get("scope") == "00" and _global(_v6(a.get("addr")))]
    v.check(relay.get("v6") is not None and not glob6, "5.3a: the relay has no global IPv6 address (%s)" % glob6)
    # 5.3a the per-run bridge
    nets = network if isinstance(network, list) else [network]
    v.check(len(nets) == 1 and nets[0].get("EnableIPv6") is False,
            "5.3a: the attempt's per-run bridge has EnableIPv6=false (%s)" % [n.get("EnableIPv6") for n in nets])
    # AC-1.4 / I2: one binding on relay, forwarder, socket volume and bridge, equal to the relay's own configuration
    try:
        conf = json.loads(E["Config"]["Cmd"][7])
    except (KeyError, IndexError, TypeError, ValueError):
        conf = {}
    b = conf.get("binding_digest")
    labels = {"relay": (E["Config"].get("Labels") or {}).get(LABEL_EGRESS), "forwarder": (F["Config"].get("Labels") or {}).get(LABEL_EGRESS),
              "bridge": (nets[0].get("Labels") or {}).get(LABEL_EGRESS) if nets else None}
    vols = [x for x in volumes if (x.get("Labels") or {}).get(LABEL_EGRESS)]
    labels["egv"] = (vols[0].get("Labels") or {}).get(LABEL_EGRESS) if len(vols) == 1 else None
    v.check(bool(b) and all(x == b for x in labels.values()),
            "AC-1.4/I2: relay, forwarder, socket volume and bridge carry one wf.egress.binding equal to the relay's own configured "
            "binding_digest %s (%s)" % (str(b)[:12], {k: str(x)[:12] for k, x in labels.items()}))
    v.obs("sandbox wf.egress.binding label: %s (the sandbox carries the backend's labels only, container.py _egress_stack)"
          % (S["Config"].get("Labels") or {}).get(LABEL_EGRESS))
    prof = (catalogue.get("profiles") or {}).get(profile) or {}
    v.check(conf.get("policy_digest") == prof.get("policy_digest") and conf.get("hosts") == sorted(prof.get("hosts") or []),
            "AC-1.4: the relay's configured policy digest and hosts are the installed profile %s's (%s %s)"
            % (profile, str(conf.get("policy_digest"))[:12], conf.get("hosts")))
    # AC-2.3: relay and forwarder hardening, from the daemon's own inspection
    for role, c in (("relay", E), ("forwarder", F)):
        hc, cf = c["HostConfig"], c["Config"]
        got = {"user": cf.get("User"), "cap_drop": hc.get("CapDrop"), "ro": hc.get("ReadonlyRootfs"),
               "nnp": "no-new-privileges" in (hc.get("SecurityOpt") or []), "pids": hc.get("PidsLimit"), "mem": hc.get("Memory"),
               "cpu": hc.get("NanoCpus"), "ports": bool(hc.get("PortBindings")) or bool((c.get("NetworkSettings") or {}).get("Ports")),
               "priv": hc.get("Privileged"), "image": _hex(c.get("Image")) == _hex(eid)}
        want = {"user": EGRESS_USER, "cap_drop": ["ALL"], "ro": True, "nnp": True, "pids": EGRESS_LIMITS["PidsLimit"],
                "mem": EGRESS_LIMITS["Memory"], "cpu": EGRESS_LIMITS["NanoCpus"], "ports": False, "priv": False, "image": True}
        v.check(got == want, "AC-2.3: the %s runs the enforcement image as %s, cap-drop ALL, read-only root, no-new-privileges, "
                "pids 96, 256 MiB, 0.5 CPU, no published port, not privileged (%s)" % (role, EGRESS_USER,
                                                                                         {k: x for k, x in got.items() if want[k] != x} or "as required"))
    mounts = [m.get("Destination") for m in W.get("Mounts") or []]
    v.check(EGRESS_MOUNT not in mounts, "AC-2.3: the worker does not mount the relay's socket volume (%s)" % mounts)
    # N6 (operator decision 6): a fresh clean-bootstrap container in the same pod
    if twin_inspect is None:
        v.check(False, "N6: the clean-bootstrap twin was created and inspected")
        return v
    t = twin_inspect
    prefix, had = worker_prefix(W["Config"].get("Cmd"))
    tc = t["Config"].get("Cmd") or []
    same = {k: (t["HostConfig"].get(k), W["HostConfig"].get(k)) for k in TWIN_HOST_KEYS}
    diff = {k: x for k, x in same.items() if x[0] != x[1]}
    v.check(had and prefix == BOOTSTRAP_PREFIX and tc[:len(prefix)] == BOOTSTRAP_PREFIX and EGRESS_FLAG not in tc,
            "N6: the twin starts the product's bootstrap (%s) without --egress-proxy; the worker's own Cmd carries it"
            % " ".join(BOOTSTRAP_PREFIX[3:4]))
    v.check(_hex(t.get("Image")) == _hex(W.get("Image")) and t["Config"].get("User") == W["Config"].get("User") and not diff,
            "N6: same image, user and HostConfig profile as the attempt's worker, joined to the same pod (%s)" % (diff or
                                                                                                                 W["HostConfig"].get("NetworkMode")))
    tenv = [e.split("=", 1)[0] for e in t["Config"].get("Env") or []]
    v.check(not [n for n in tenv if "proxy" in n.lower()], "N6: the twin's container Env holds no proxy variable (%s)" % tenv)
    v.check(twin_exit == 0, "N6: the twin's bootstrap read its (empty) payload and ran the probe, exit %s" % twin_exit)
    if not isinstance(twin, dict):
        v.check(False, "N6: the twin printed its observations")
        return v
    env = twin.get("env") or {}
    v.check(env.get("names") is not None and not env.get("proxy_vars") and set(env.get("names") or []) <= set(BOOTSTRAP_ENV),
            "N6: the bootstrapped process environment is the bootstrap allowlist only, no proxy variable (%s)" % env.get("names"))
    v.check(twin.get("getproxies") == [], "N6: the standard library finds no proxy (%s)" % twin.get("getproxies"))
    v.check(str(twin.get("default_client", "")).startswith("failed"),
            "N6: a default HTTPS client (no proxy) cannot reach %s (%s)" % (ids.get("host"), twin.get("default_client")))
    v.check(twin.get("ifaces") == ["lo"], "N6: the twin has only lo (%s)" % twin.get("ifaces"))
    ttcp = {k: x for k, x in (twin.get("tcp") or {}).items() if not x.startswith("skipped")}
    v.check(bool(ttcp) and not _fails(ttcp), "N6: every direct TCP target fails from the twin (%d; connected %s)" % (
        len(ttcp), _fails(ttcp) or "none"))
    v.check(not [k for k, x in (twin.get("udp") or {}).items() if x == "answered"] and
            all(not isinstance(x, list) for x in (twin.get("resolve") or {}).values()),
            "N6: no UDP answer and no name resolution from the twin")
    tp = (twin.get("proxy") or {}).get("positive") or {}
    v.check(tp.get("status") == "200", "N6 positive control: only an EXPLICIT CONNECT to the pod's 127.0.0.1:3128 is answered (%s)" % tp)
    return v


def _v6(h):
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        return h


def _att(x, ref="execute"):
    return [a for a in (x.get("attempts") or []) if a.get("ref") == ref]


def _ev_list(events, kind=None, ident=None):
    """Container events of KIND, time-ordered; with IDENT (round 20, §7.53) only that exact container's: an attempt runs
    more than one plane (the self-test planes first), so a kind alone names several containers."""
    out = []
    for e in events:
        at = (e.get("Actor") or {}).get("Attributes") or {}
        cid = (e.get("Actor") or {}).get("ID") or e.get("id")
        if (kind is None or at.get("wf.kind") == kind) and (ident is None or cid == ident):
            out.append((int(e.get("timeNano") or 0), e.get("Action") or e.get("status"), at))
    return sorted(out, key=lambda t: t[0])


def _first(events, kind, actions, ident=None):
    for t, act, at in _ev_list(events, kind, ident):
        if str(act).split(":")[0] in actions:
            return t, act, at
    return None


def judge_loss(mode, x, events, role, killed=None):
    """5.6b (midrun, role forwarder) and 5.6c (exitslice, role relay: the worker exited inside the first wait)."""
    v = Verdict()
    if not v.check(bool(x.get("ok")), "the run's durable state is readable"):
        return v
    ex = _att(x)
    v.obs("execute attempts: %s" % [(a.get("seq"), a.get("state"), (a.get("summary") or {}).get("class"),
                                     (a.get("summary") or {}).get("exit_code")) for a in ex])
    a = ex[0] if ex else {}
    s, r = a.get("summary") or {}, a.get("result") or {}
    lost = s.get("class") == EGRESS_LOST or a.get("state_reason") == EGRESS_LOST
    if mode == "exitslice" and not lost:
        v.append(("RETRY", "the scenario was not exercised: no enforcement loss was recorded (the worker finished before the kill)"))
        return v
    if mode == "exitslice" and s.get("exit_code") is None and lost:
        v.append(("RETRY", "the loss was caught mid-run by the loop-top check (exit_code null): not the exit slice"))
        return v
    v.check(len(ex) == 1, "I11: exactly one execute attempt: %s is never retried (%d)" % (EGRESS_LOST, len(ex)))
    v.check(lost, "the attempt ended %s (%s/%s)" % (EGRESS_LOST, s.get("class"), a.get("state_reason")))
    cr = a.get("cancel_request") or {}
    v.check((cr.get("by"), cr.get("reason")) == ("egress-health", EGRESS_LOST),
            "I11: the cancel ledger's first request is egress-health/%s (%s)" % (EGRESS_LOST, cr))
    v.check(r.get("error_code") == EGRESS_LOST and (r.get("detail") or {}).get("lost") == [role] and r.get("ok") is not True,
            "the controller's result: never ok, error %s, lost roles [%s] (%s)" % (EGRESS_LOST, role, r))
    if mode == "exitslice":
        v.check(s.get("exit_code") == 0, "5.6c: the attempt record keeps the worker's exit (exit_code %s, non-null): the loss was "
                "found by the post-wait check of the exit slice (run.py _wait)" % s.get("exit_code"))
    else:
        v.check(s.get("exit_code") is None, "5.6b: the worker was stopped mid-run (exit_code %s: no worker exit recorded)" % s.get("exit_code"))
    run = x.get("run") or {}
    v.check(run.get("result") != "accepted" and run.get("state") == "closed",
            "the run closed and never reached success (%s/%s)" % (run.get("state"), run.get("result")))
    v.check(all(z.get("state") not in ("running", "claimed") for z in x.get("attempts") or []), "no attempt is left running")
    if not killed:
        v.append(("BLOCKED", "the killed container's id was not given: its die cannot be told from a self-test plane's"))
        return v
    k = _first(events, "egr" if role == "relay" else "fwd", ("die",), killed)
    w = _first(events, "wrk", ("kill", "die"))
    v.check(k is not None and w is not None and k[0] < w[0],
            "daemon events: the %s's die precedes the worker's first kill/die (%s before %s)" % (
                role, k and k[1], w and w[1]))
    if mode == "exitslice":
        wd, wk = _first(events, "wrk", ("die",)), _first(events, "wrk", ("kill",))
        v.check(wd is not None and str(wd[2].get("exitCode")) == "0" and (wk is None or wk[0] > wd[0]),
                "5.6c: the worker exited by itself with code 0 before anything killed it (die exitCode %s)" % (wd and wd[2].get("exitCode")))
    return v


def judge_cancelloss(x, events, killed=None):
    """5.6d (I11a): the operator's cancel is the ledger's first request AND the loss of the relay, killed before the controller
    terminated anything, is recorded next to it; never ok; not accepted."""
    v = Verdict()
    if not v.check(bool(x.get("ok")), "the run's durable state is readable"):
        return v
    ex = _att(x)
    a = ex[0] if ex else {}
    if not killed:
        v.append(("BLOCKED", "the killed relay's id was not given: its kill cannot be told from a self-test relay's die"))
        return v
    k = _first(events, "egr", ("kill", "die"), killed)
    w = _first(events, "wrk", ("kill", "die"))
    if k is None or w is None or k[0] > w[0]:
        v.append(("RETRY", "the relay's kill did not precede the controller's own termination of the worker (relay %s, worker %s): "
                  "a loss record would be vacuous" % (k and k[0], w and w[0])))
        return v
    v.check(True, "daemon events: the relay was killed before the controller's own termination of the plane began")
    cr = a.get("cancel_request") or {}
    v.check(str(cr.get("by", "")).startswith("operator:") and cr.get("reason") == "operator_cancel",
            "I11a: the cancel ledger's first request is the operator's (%s)" % cr)
    pg = a.get("cancel_progress") or {}
    v.check("relay" in (pg.get("egress_lost") or []), "I11a: the cancel progress records the lost role next to it (%s)" % pg)
    r = a.get("result") or {}
    fr = (r.get("detail") or {}).get("first_request") or {}
    v.check(r.get("ok") is not True and r.get("error_code") == EGRESS_LOST and str(fr.get("by", "")).startswith("operator:")
            and fr.get("reason") == "operator_cancel",
            "I11a: the result is never ok, names %s and keeps the operator's request in its detail (%s)" % (EGRESS_LOST, r))
    s = a.get("summary") or {}
    v.check(s.get("class") == EGRESS_LOST, "the attempt is recorded %s, not an operator cancel only (%s)" % (EGRESS_LOST, s.get("class")))
    v.check(len(ex) == 1, "one execute attempt (%d)" % len(ex))
    run = x.get("run") or {}
    v.check(run.get("state") == "closed" and run.get("result") != "accepted", "the run closed, not accepted (%s/%s)" % (
        run.get("state"), run.get("result")))
    return v


def judge_nonglobal(plan, pre, conn, x, network):
    """5.2c and 5.3b on the installed relay (P10)."""
    v = Verdict()
    res = (pre or {}).get("resolve") or {}
    px = (conn or {}).get("proxy") or {}
    pos = px.get("positive") or {}
    v.check(pos.get("status") == "200" and str(pos.get("tls", "")).startswith("ok"),
            "positive control: CONNECT %s under the test profile is 200 and TLS completes (%s)" % (plan["host"], pos))
    ex = _att(x)
    relay = [d for a in ex for d in a.get("relay") or []]
    nets = network if isinstance(network, list) else [network]
    v.check(len(nets) == 1 and nets[0].get("EnableIPv6") is False, "precondition: the per-run bridge has EnableIPv6=false")
    glob6 = [a for a in (pre or {}).get("v6") or [] if a.get("scope") == "00" and _global(_v6(a.get("addr")))]
    v.check((pre or {}).get("v6") is not None and not glob6, "precondition: the relay has no global IPv6 address (%s)" % glob6)
    done = {"v4_nonglobal": 0, "v6_nonglobal": 0, "mapped": 0, "aaaa_global": 0}
    for name, e in sorted(plan["names"].items()):
        ans = res.get(name)
        if e.get("withheld"):
            contacted = bool(px.get(name)) or any(d.get("host") == name for d in relay)
            if not v.check(not contacted, "%s (%s): a host-directed name withheld under the 5.2b containment constraint was "
                           "never contacted (worker %s, relay entries %d)" % (name, e["address"], px.get(name),
                                                                              len([d for d in relay if d.get("host") == name]))):
                continue
            v.notrun("%s %s -> %s: host-directed (the hypervisor's host side), withheld under the 5.2b containment "
                     "constraint (operator decision 2026-12-21): not contacted, so not evidenced on the installed relay" % (
                         {"v4_nonglobal": "5.2c", "v6_nonglobal": "5.2c", "mapped": "5.3b mapped"}.get(e["class"], e["class"]),
                         name, e["expect"]))
            continue
        if not precheck_ok(e, ans):
            v.obs("%s (%s): the pre-check from inside the relay answered %s, not %s: not contacted (BLOCKED by environment for "
                  "this name)" % (name, e["class"], ans, e["expect"]))
            continue
        got = px.get(name) or {}
        recs = [d for d in relay if d.get("host") == name]
        if e["class"] == "aaaa_global":
            ok = v.check(got.get("status") == "200" and got.get("received") == 0 and got.get("closed") in ("eof", "timeout")
                         and bool(recs) and all((d.get("decision"), d.get("reason"), d.get("up"), d.get("down")) ==
                                                ("failed", "connect_failed", 0, 0) for d in recs),
                         "5.3b AAAA-only %s -> %s: FAIL-CLOSED AT CONNECT (a connection failure, NOT a policy refusal: the "
                         "relay's address policy admits a global AAAA, egress_relay.py address_allowed); zero transferred "
                         "bytes (worker received %s, relay up/down %s)" % (name, e["expect"], got.get("received"),
                                                                           [(d.get("decision"), d.get("reason"), d.get("up"), d.get("down")) for d in recs]))
        else:
            ok = v.check(got.get("status") == "403" and bool(recs) and all(
                (d.get("decision"), d.get("reason"), d.get("up"), d.get("down")) == ("denied", "forbidden_address", 0, 0) for d in recs),
                "%s %s -> %s: the relay refused at resolution, 403 forbidden_address, no byte either way (%s %s)" % (
                    {"v4_nonglobal": "5.2c", "v6_nonglobal": "5.2c", "mapped": "5.3b mapped"}[e["class"]], name, e["expect"],
                    got.get("status"), [(d.get("decision"), d.get("reason")) for d in recs]))
        if ok:
            done[e["class"]] += 1
    allowed = [d for d in relay if d.get("decision") == "allowed"]
    v.check(all(d.get("host") == plan["host"] for d in allowed),
            "no wildcard name was ever spliced: every allowed relay entry names %s (%s)" % (plan["host"], allowed[:3]))
    for cls, row in (("v4_nonglobal", "5.2c (non-global IPv4 answers)"), ("v6_nonglobal", "5.2c (non-global IPv6 answers)"),
                     ("mapped", "5.3b mapped (::ffff:) answers"), ("aaaa_global", "5.3b AAAA-only")):
        if done[cls]:
            v.check(True, "%s exercised on the installed relay: %d name(s)" % (row, done[cls]))
        else:
            v.blocked("%s: no name's public answer matched its plan (pre-check above): BLOCKED by environment, never faked" % row)
    return v


def judge_n1(mode, facts, x, host, denied=None):
    """N1: a host outside the profile is denied before any byte reaches it. mode synthetic (P18: the synthetic adapter's
    probe names `denied`) or cli (P19: the pinned Claude Code CLI with the synthetic value; the provider is not in the
    profile). The relay logs a host_denied CONNECT as host "invalid" (parse_head raises before the host is bound), so
    the denial is counted against the launch self-check's own fixed refusals (one host_denied per ip_literal)."""
    v = Verdict()
    if not v.check(bool(x.get("ok")) and bool(facts.get("ok")), "the run's durable state is readable"):
        return v
    ex = _att(x)
    v.check(len(ex) == 1, "N1: one execute attempt, never retried (%d)" % len(ex))
    a = ex[0] if ex else {}
    v.check(a.get("state") != "succeeded", "N1: the harness attempt did not succeed (%s %s)" % (a.get("state"), (a.get("summary") or {}).get("class")))
    relay = a.get("relay") or []
    n_deny = len([d for d in relay if d.get("reason") == "host_denied" and d.get("decision") == "denied"])
    n_self = len([d for d in relay if d.get("reason") == "ip_literal"])
    v.check(n_self >= 1 and n_deny - n_self >= 1,
            "N1: the relay denied the harness's CONNECT(s) host_denied: %d host_denied against %d launch self-check run(s) "
            "(each adds exactly one)" % (n_deny, n_self))
    named = [d for d in relay if d.get("host") not in (host, "invalid")]
    v.check(not named, "N1: no CONNECT for any host outside the profile passed the host check (%s)" % named[:4])
    v.check(not [d for d in relay if _provider(d.get("host"))], "N1: no relay entry names a provider host")
    moved = [d for d in relay if d.get("host") != host and (d.get("up") or d.get("down"))]
    v.check(not moved, "N1: zero bytes moved for every entry that is not the profile host %s (%s)" % (host, moved[:3]))
    v.check(all(d.get("host") == host for d in relay if d.get("decision") == "allowed"),
            "N1: every allowed entry names the profile host %s only" % host)
    fa = [t for t in facts.get("tasks") or [] if t.get("ref") == "execute"]
    fat = (fa[0].get("attempts") or [{}])[-1] if fa else {}
    if mode == "synthetic":
        eg = [e for e in fat.get("events") or [] if e.get("type") == "egress"]
        v.check(any(e.get("host") == denied and e.get("result") == "denied" and e.get("status") == "403" for e in eg),
                "N1s: the worker's probe of %s through the proxy was answered 403 (%s)" % (denied, eg))
    else:
        v.obs("N1c: the CLI's own result line: %s" % fat.get("claude"))
        v.obs("N1c: exposures (names only): %s" % [(e.get("grant_name"), e.get("source_kind")) for e in facts.get("exposures") or []])
    run = x.get("run") or {}
    v.check(run.get("state") == "closed" and run.get("result") != "accepted", "N1: the run closed, not accepted (%s/%s)" % (
        run.get("state"), run.get("result")))
    return v


def _plane(inspect, attempt):
    out = {}
    for c in inspect:
        lab = c["Config"].get("Labels") or {}
        if lab.get("wf.attempt") == attempt and not lab.get("wf.g1"):
            out.setdefault(lab.get("wf.kind"), []).append(c)
    return out


def judge_crash(stage, a):
    v = Verdict()
    if stage == "held":
        insp, x = a["plane"], a["xatt"]
        pl = _plane(insp, a["attempt"])
        kinds = a["kinds"]
        st = {k: [(c.get("State") or {}).get("Status") for c in pl.get(k, [])] for k in kinds}
        v.check(st == {k: ["running"] for k in kinds}, "5.7a: after the controller's SIGKILL every container of the plane is still "
                "running, one each (daemon inspection, %.1f s after the kill): %s" % (a["elapsed"], st))
        nonces = [(c["Config"].get("Labels") or {}).get("wf.nonce") for k in kinds for c in pl.get(k, [])]
        v.check(None not in nonces and len(set(nonces)) == len(nonces), "I12a: one nonce per container (%d distinct)" % len(set(nonces)))
        atts = [z for z in x.get("attempts") or [] if z.get("attempt_id") == a["attempt"]]
        rows = (atts[0].get("obligations") if atts else None) or []
        # round 20 (§7.53): the attempt's self-test planes leave their own (kind, role) rows, released; the live plane's
        # row of each key must be the ONE non-terminal row and held, and every held container row must name a container
        # of the running plane (identity, not a key collapsed to whichever row came last)
        keys = {}
        for r in rows:
            keys.setdefault((r["kind"], r["role"]), []).append(r["state"])
        live = sorted({r["state"] for r in rows if r["state"] not in TERMINAL_OB})
        want = PLANE_KEYS[a["keys"]]
        open_by_key = {k: [st for st in keys.get(k, []) if st not in TERMINAL_OB] for k in want}
        plane_ids = {c.get("Id") for k in kinds for c in pl.get(k, [])}
        held_ctr = [r.get("object_id") for r in rows if r["kind"] == "container" and r["state"] == "held"]
        v.check(bool(rows) and all(o == ["held"] for o in open_by_key.values()) and live == ["held"]
                and bool(held_ctr) and all(i in plane_ids for i in held_ctr),
                "5.7a: every live obligation of the attempt is HELD by identity (one per key, each held container in the "
                "running plane), nothing assumed dead (%s; %d held container row(s), %d in the plane)" % (
                    sorted("%s/%s=%s" % (k[0], k[1], ",".join(st)) for k, st in keys.items()), len(held_ctr),
                    len([i for i in held_ctr if i in plane_ids])))
        v.check(bool(atts) and atts[0].get("state") in ("running", "claimed"),
                "the attempt is still open in the store (%s)" % (atts[0].get("state") if atts else None))
    elif stage == "claim":
        c = a["claim"]
        o = c.get("outcome") or {}
        if o.get("claimed"):
            v.check(False, "5.7a: a SECOND CLAIM WAS GRANTED (attempt %s): the run is discarded" % o.get("attempt_id"))
            return v
        t, t2 = c.get("task") or {}, c.get("task_after") or {}
        v.check(t.get("state") in ("running", "claimed") and t.get("lease_holder") not in (None, SECOND_HOLDER),
                "5.7a: the task was held by the service's lease when claimed again (%s, holder %s, expires %s, now %s)" % (
                    t.get("state"), t.get("lease_holder"), t.get("lease_expires_at"), c.get("now")))
        v.check(o.get("code") == "invalid_transition" and "lease" in str(o.get("message")),
                "5.7a: the production guarded claim (forgerun.Store.claim, as the service identity, on the live store) is REFUSED: "
                "%s: %s" % (o.get("code"), o.get("message")))
        v.check(c.get("changed") == [] and t == t2, "5.7a: no side effect: all %s tables of the store are byte-identical after "
                "the refused claim (changed: %s), the task's lease and fence counter unchanged" % (c.get("tables"), c.get("changed")))
        v.check(a["ps_before"] == a["ps_after"], "5.7a: no second grant on the daemon: the run's containers are the same before and "
                "after (%d)" % len(a["ps_after"]))
    elif stage == "growth":
        relay, cat, probe = a["relay"], a["catalogue"], a["probe"]
        try:
            conf = json.loads(relay["Config"]["Cmd"][7])
        except (KeyError, IndexError, TypeError, ValueError):
            conf = {}
        hosts = ((cat.get("profiles") or {}).get(a["profile"]) or {}).get("hosts") or []
        v.check(a["added"] in hosts, "5.7b positive control: the grown catalogue is in effect for a new resolution (%s)" % hosts)
        v.check(conf.get("hosts") == [a["host"]] and conf.get("binding_digest") == (relay["Config"].get("Labels") or {}).get(LABEL_EGRESS)
                and (relay.get("State") or {}).get("Running") is True,
                "5.7b: the running relay keeps its bound hosts %s and binding (Config.Cmd, daemon inspection)" % conf.get("hosts"))
        px = (probe or {}).get("proxy") or {}
        v.check((px.get("bound") or {}).get("status") == "200" and (px.get("added") or {}).get("status") == "403",
                "5.7b: through the orphaned plane the bound host is allowed (200) and the ADDED host refused (403): %s/%s" % (
                    (px.get("bound") or {}).get("status"), (px.get("added") or {}).get("status")))
        v.check(a["restored"], "5.7b: the catalogue's exact bytes were restored afterwards (sha256 equal)")
    elif stage == "twin":
        t0, t1, x = a["twin0"], a["twin1"], a["xatt"]
        v.check(t1 is not None and t1.get("Id") == t0.get("Id") and (t1.get("State") or {}).get("Status") == "created"
                and t1["Config"].get("Labels") == t0["Config"].get("Labels"),
                "5.8: the seeded look-alike (same run, attempt and nonce labels) is untouched after the live service's recovery "
                "and the operator's reconcile: neither started, removed nor relabelled")
        adopted = [i for z in x.get("attempts") or [] for i in (z.get("ops") or {}).get("adopted") or []]
        v.check(t0.get("Id") not in adopted, "5.8: the look-alike was never adopted (adopted: %s)" % adopted)
        text = json.dumps(a.get("diag") or {}) + json.dumps(a.get("reconcile") or {})
        if "ownership_mismatch" in text:
            v.check(True, "5.8 (I12b literal): the reconcile reports ownership_mismatch for the seeded nonce")
        else:
            v.blocked("5.8 (I12b literal ownership_mismatch): not producible driver-only on the installed node: a held obligation "
                      "names its object by recorded id (forgeworker/quiesce.py _settle_object/_remove_recorded); nonce adoption, "
                      "where two containers on one nonce are ownership_mismatch, runs only for a row whose create answer was lost "
                      "(no object id), a state only a daemon-socket interposer reaches (FIX X9, real daemon)")
    elif stage == "final":
        x0, x = a["xatt0"], a["xatt"]
        z0 = [z for z in x0.get("attempts") or [] if z.get("attempt_id") == a["attempt"]]
        z1 = [z for z in x.get("attempts") or [] if z.get("attempt_id") == a["attempt"]]
        c0 = (z0[0].get("ops") or {}).get("creates") if z0 else None
        c1 = (z1[0].get("ops") or {}).get("creates") if z1 else None
        v.check(c0 is not None and c0 == c1, "5.7c: the recovery and reconcile created nothing: the attempt's ops journal holds the "
                "same %s create(s) as before the kill (%s)" % (c0, c1))
        rows = (z1[0].get("obligations") if z1 else None) or []
        v.check(bool(rows) and all(r["state"] in TERMINAL_OB for r in rows),
                "5.7c: every obligation of the attempt is terminal (%s)" % sorted({r["state"] for r in rows}))
        v.check(bool(z1) and z1[0].get("state") not in ("running", "claimed", "succeeded"),
                "the orphaned attempt was resolved, never succeeded (%s %s)" % (z1[0].get("state") if z1 else None,
                                                                                z1[0].get("state_reason") if z1 else None))
        creates = [i for i in a["creates"] if i and i != a.get("twin")]
        v.check(not creates, "5.7c: the daemon saw no container create of the run between the kill and the restart other than the "
                "seeded look-alike (%s)" % creates)
        v.check(not a["net_creates"], "5.7c: no network or volume was created between the kill and the restart (%s)" % a["net_creates"])
        n = len([z for z in x.get("attempts") or [] if z.get("ref") == "execute"])
        v.check(n == 1, "no second execute attempt was dispatched (%d)" % n)
        run = x.get("run") or {}
        v.check(run.get("state") == "closed" and run.get("result") != "accepted", "the run closed, not accepted (%s/%s)" % (
            run.get("state"), run.get("result")))
    return v


# ── evidence retention (P21, E5/E6) ───────────────────────────────────────────────────────────────────────────
SECTION = re.compile(r"^# ([A-Z]+[0-9]+[a-z]?)\b")
TOTAL = re.compile(r"^[A-Za-z0-9_.-]+: [0-9]+ passed, [0-9]+ failed")
RECONCILE = re.compile(r"reconcil", re.I)


def suite_evidence(path, name):
    lines = _lines(path)
    sections, cur, notrun, rec, total = {}, None, [], [], None
    for ln in lines:
        m = SECTION.match(ln)
        if m:
            cur = m.group(1)
            sections.setdefault(cur, 0)
            continue
        if ln.startswith("  FAIL:"):
            sections[cur or "-"] = sections.get(cur or "-", 0) + 1
        if TOTAL.match(ln):
            total = ln.strip()
        if "NOT RUN" in ln or "SKIPPED" in ln:
            notrun.append(ln.strip()[:200])
        if RECONCILE.search(ln) and ln.startswith("#"):
            rec.append(ln.strip()[:300])
    return {"suite": name, "lines": len(lines), "sections": sections, "total": total, "not_run": notrun[:5],
            "reconcile": rec[:60]}


def evidence(runs, expect):
    v = Verdict()
    names = sorted(d for d in os.listdir(runs) if os.path.isfile(os.path.join(runs, d, "out.log"))) if os.path.isdir(runs) else []
    missing = [n for n in expect if n not in names]
    v.check(not missing, "E5: every expected suite log is present (%s; missing %s)" % (names, missing or "none"))
    for n in names:
        s = suite_evidence(os.path.join(runs, n, "out.log"), n)
        failing = {k: c for k, c in s["sections"].items() if c}
        rc = (_lines(os.path.join(runs, n, "rc")) or ["none"])[0]
        v.append(("INFO", "E5 suite %s: exit %s; %s; %d section(s) %s; FAIL lines per section %s%s" % (
            n, rc, s["total"] or "no summary line", len(s["sections"]), ",".join(sorted(s["sections"])), failing or "none",
            ("; not run: %s" % s["not_run"]) if s["not_run"] else "")))
        for r in s["reconcile"]:
            v.append(("INFO", "E6 suite %s reconcile: %s" % (n, r)))
    return v


# ── command line ────────────────────────────────────────────────────────────────────────────────────────────
def main(argv):
    ap = argparse.ArgumentParser(prog="wf008c-g1-net.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe-src")
    s = sub.add_parser("net-params")
    s.add_argument("--mode", choices=("pod", "relay", "twin"), required=True)
    s.add_argument("--ports", default="")
    s.add_argument("--gateway", default="")
    s.add_argument("--relay-ip", dest="relay_ip", default="")
    s.add_argument("--bridge-gw", dest="bridge_gw", default="")
    s.add_argument("--host", default="example.com")
    s.add_argument("--upstream", default="", help="the guest stub's upstream resolver addresses (space separated)")
    s = sub.add_parser("nonglobal-plan")
    s.add_argument("--host", default="example.com")
    s.add_argument("--gateway", default="")
    s = sub.add_parser("nonglobal-connect")
    s.add_argument("--plan", required=True)
    s.add_argument("--pre", required=True)
    s = sub.add_parser("catalogue-add")
    s.add_argument("--in", dest="src", required=True)
    s.add_argument("--profile", required=True)
    s.add_argument("--host", action="append", default=[])
    s.add_argument("--plan")
    s.add_argument("--class", dest="cls", default="project")
    s = sub.add_parser("patch-req")
    s.add_argument("src")
    s.add_argument("dst")
    s.add_argument("--set", action="append", default=[])
    s = sub.add_parser("n6spec")
    s.add_argument("--worker", required=True)
    s.add_argument("--params", required=True)
    s = sub.add_parser("seedspec")
    s.add_argument("--worker", required=True)
    s.add_argument("--image", required=True)
    s = sub.add_parser("engine-create")
    s.add_argument("--sock", required=True)
    s.add_argument("--name", required=True)
    s = sub.add_parser("mainpid")
    s.add_argument("--unit", required=True)
    s = sub.add_parser("ctlpid")
    s.add_argument("--unit", required=True)
    s.add_argument("--attempt", required=True)
    s = sub.add_parser("signal")
    s.add_argument("--pid", type=int, required=True)
    s.add_argument("--start", required=True)
    s.add_argument("--sig", choices=("STOP", "CONT", "KILL"), required=True)
    s.add_argument("--after", type=float, default=0)
    s.add_argument("--unless-file", dest="unless_file")
    s = sub.add_parser("wait-dead")
    s.add_argument("--pid", type=int, required=True)
    s.add_argument("--start", required=True)
    s.add_argument("--seconds", type=float, default=10)
    s = sub.add_parser("stopped")
    s.add_argument("--pid", type=int, required=True)
    s.add_argument("--start", required=True)
    s = sub.add_parser("await-start")
    s.add_argument("--events", required=True)
    s.add_argument("--seconds", type=float, default=900)
    s = sub.add_parser("sleep-until")
    s.add_argument("--ns", type=int, required=True)
    s.add_argument("--plus", type=float, required=True)
    s = sub.add_parser("xatt")
    s.add_argument("--release")
    s.add_argument("--state", required=True)
    s.add_argument("--db")
    s.add_argument("run")
    s = sub.add_parser("claim2")
    s.add_argument("--release")
    s.add_argument("--run-repo", dest="run_repo", required=True)
    s.add_argument("--run", required=True)
    s.add_argument("--ref", default="execute")
    s.add_argument("--holder", default=SECOND_HOLDER)
    s.add_argument("--request-id", dest="request_id", required=True)
    s = sub.add_parser("judge-net")
    for k in ("pod", "relay", "twin", "inspect", "network", "volumes", "catalogue", "twin-inspect"):
        s.add_argument("--" + k, dest=k.replace("-", "_"))
    for k in ("guard-before", "guard-after", "resolver"):
        s.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    s.add_argument("--twin-exit", dest="twin_exit", type=int)
    s.add_argument("--profile", required=True)
    s.add_argument("--host", default="example.com")
    s.add_argument("--eid", required=True)
    for k in ("worker", "relay-id", "fwd", "sandbox"):
        s.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    s = sub.add_parser("judge-resolver")
    for k in ("verify", "resolv", "ss-udp", "ss-tcp", "status", "status-stat", "journal"):
        s.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    s.add_argument("--now", type=float, required=True)
    s.add_argument("--uid", type=int, required=True)
    s.add_argument("--digest", required=True)
    s = sub.add_parser("judge-nonglobal")
    for k in ("plan", "pre", "connect", "xatt", "network"):
        s.add_argument("--" + k, required=True)
    s = sub.add_parser("judge-loss")
    s.add_argument("--mode", choices=("midrun", "exitslice"), required=True)
    s.add_argument("--role", choices=("relay", "forwarder"), required=True)
    s.add_argument("--xatt", required=True)
    s.add_argument("--events", required=True)
    s.add_argument("--killed-id", dest="killed", required=True)
    s = sub.add_parser("judge-cancelloss")
    s.add_argument("--xatt", required=True)
    s.add_argument("--events", required=True)
    s.add_argument("--killed-id", dest="killed", required=True)
    s = sub.add_parser("judge-n1")
    s.add_argument("--mode", choices=("synthetic", "cli"), required=True)
    s.add_argument("--facts", required=True)
    s.add_argument("--xatt", required=True)
    s.add_argument("--host", default="example.com")
    s.add_argument("--denied")
    s = sub.add_parser("judge-crash")
    s.add_argument("--stage", choices=("held", "claim", "growth", "twin", "final"), required=True)
    for k in ("plane", "xatt", "xatt0", "claim", "ps-before", "ps-after", "relay", "catalogue", "probe", "twin0", "twin1", "diag",
              "reconcile", "creates", "net-creates"):
        s.add_argument("--" + k, dest=k.replace("-", "_"))
    s.add_argument("--attempt")
    s.add_argument("--kinds", default="egr,fwd,sbx,wrk")
    s.add_argument("--keys", default="egress", choices=sorted(PLANE_KEYS))
    s.add_argument("--elapsed", type=float, default=0)
    s.add_argument("--profile")
    s.add_argument("--host", default="example.com")
    s.add_argument("--added", default="example.net")
    s.add_argument("--restored", default="no")
    s.add_argument("--twin")
    s = sub.add_parser("evidence")
    s.add_argument("--runs", required=True)
    s.add_argument("--expect", default="")
    a = ap.parse_args(argv)

    if a.cmd == "probe-src":
        sys.stdout.write(probe_source())
        return 0
    if a.cmd == "net-params":
        ports = sorted({int(p) for p in a.ports.split() if p.isdigit() and 0 < int(p) < 65536})
        print(json.dumps(net_params(ports, a.gateway, a.relay_ip, a.bridge_gw, a.host, a.mode, a.upstream.split()),
                         sort_keys=True))
        return 0
    if a.cmd == "nonglobal-plan":
        print(json.dumps(nonglobal_plan(a.host, a.gateway or None), sort_keys=True))
        return 0
    if a.cmd == "nonglobal-connect":
        print(json.dumps(nonglobal_connect(_load(a.plan), _last_json(a.pre) or {}), sort_keys=True))
        return 0
    if a.cmd == "catalogue-add":
        cat = _load(a.src)
        hosts = list(a.host) + ([h for h in _load(a.plan)["hosts"]] if a.plan else [])
        prof = cat["profiles"].setdefault(a.profile, {"destinations": []})
        have = {d["host"] for d in prof["destinations"]}
        prof["destinations"] += [{"host": h, "class": a.cls} for h in hosts if h not in have]
        print(json.dumps(cat, sort_keys=True))
        return 0
    if a.cmd == "patch-req":
        r = _load(a.src)
        for kv in a.set:
            k, _, val = kv.partition("=")
            cur = r
            parts = k.split(".")
            for p in parts[:-1]:
                cur = cur.setdefault(p, {})
            cur[parts[-1]] = json.loads(val)
        with open(a.dst, "w", encoding="utf-8") as f:
            json.dump(r, f)
        return 0
    if a.cmd == "n6spec":
        print(json.dumps(n6spec(_load(a.worker)[0], probe_source(), a.params)))
        return 0
    if a.cmd == "seedspec":
        print(json.dumps(seedspec(_load(a.worker)[0], a.image)))
        return 0
    if a.cmd == "engine-create":
        print(engine_create(a.sock, a.name, json.load(sys.stdin)))
        return 0
    if a.cmd == "mainpid":
        print("%d %s" % mainpid(a.unit))
        return 0
    if a.cmd == "ctlpid":
        main_pid, _st = mainpid(a.unit)
        found = find_controllers(a.attempt, a.unit)
        if len(found) != 1:
            raise SystemExit("expected exactly one controller of attempt %s, found %s" % (a.attempt, found))
        pid, start, ppid = found[0]
        if ppid != main_pid:
            raise SystemExit("the controller %d is not a child of the service's main process %d (ppid %d)" % (pid, main_pid, ppid))
        print("%d %s" % (pid, start))
        return 0
    if a.cmd == "signal":
        if a.after:
            end = time.monotonic() + a.after
            while time.monotonic() < end:
                if a.unless_file and os.path.exists(a.unless_file):
                    return 0
                time.sleep(1)
            if a.unless_file and os.path.exists(a.unless_file):
                return 0
            if dead(a.pid, a.start):
                return 0
        send_signal(a.pid, a.start, a.sig)
        return 0
    if a.cmd == "wait-dead":
        end = time.monotonic() + a.seconds
        while time.monotonic() < end:
            if dead(a.pid, a.start):
                return 0
            time.sleep(0.05)
        return 1
    if a.cmd == "stopped":
        st = _stat(a.pid)
        return 0 if st and st["start"] == a.start and st["state"] in ("T", "t") else 1
    if a.cmd == "await-start":
        end = time.monotonic() + a.seconds
        while time.monotonic() < end:
            got = plane_of_worker(_lines(a.events))
            if got:
                print("%s %s %d %s" % got)
                return 0
            time.sleep(0.05)
        return 1
    if a.cmd == "sleep-until":
        left = a.ns / 1e9 + a.plus - time.time()
        if left > 0:
            time.sleep(left)
        print("%.3f" % (time.time() - a.ns / 1e9))
        return 0
    if a.cmd == "xatt":
        if a.release:
            _release(a.release)
        db = a.db or _db_path(os.path.join(a.state, "repo.git"))
        print(json.dumps(xatt(db, os.path.realpath(a.state), a.run), sort_keys=True, default=str))
        return 0
    if a.cmd == "claim2":
        if a.release:
            _release(a.release)
        print(json.dumps(claim2(a.run_repo, a.run, a.ref, a.holder, a.request_id), sort_keys=True, default=str))
        return 0
    if a.cmd == "judge-net":
        ids = {"worker": a.worker, "relay": a.relay_id, "forwarder": a.fwd, "sandbox": a.sandbox, "host": a.host}
        return _emit(judge_net(_last_json(a.pod) or {}, _last_json(a.relay) or {}, _last_json(a.twin) if a.twin else None,
                               _load(a.inspect), _load(a.network), _load(a.volumes), _load(a.catalogue), a.profile, ids, a.eid,
                               (_load(a.twin_inspect) or [None])[0] if a.twin_inspect else None, a.twin_exit,
                               _load(a.guard_before) if a.guard_before else None,
                               _load(a.guard_after) if a.guard_after else None,
                               bool((_load(a.resolver) or {}).get("ok")) if a.resolver else None))
    if a.cmd == "judge-resolver":
        rd = lambda p_: open(p_, encoding="utf-8", errors="replace").read()  # noqa: E731
        return _emit(judge_resolver(_last_json(a.verify), rd(a.resolv), rd(a.ss_udp), rd(a.ss_tcp), _last_json(a.status),
                                    rd(a.status_stat).strip(), a.now, a.uid, a.digest, rd(a.journal)))
    if a.cmd == "judge-nonglobal":
        return _emit(judge_nonglobal(_load(a.plan), _last_json(a.pre) or {}, _last_json(a.connect) or {}, _load(a.xatt), _load(a.network)))
    if a.cmd == "judge-loss":
        return _emit(judge_loss(a.mode, _load(a.xatt), _jsonl(a.events), a.role, a.killed))
    if a.cmd == "judge-cancelloss":
        return _emit(judge_cancelloss(_load(a.xatt), _jsonl(a.events), a.killed))
    if a.cmd == "judge-n1":
        return _emit(judge_n1(a.mode, _load(a.facts), _load(a.xatt), a.host, a.denied))
    if a.cmd == "judge-crash":
        d = {"attempt": a.attempt, "kinds": a.kinds.split(","), "keys": a.keys, "elapsed": a.elapsed, "profile": a.profile,
             "host": a.host, "added": a.added, "restored": a.restored == "yes", "twin": a.twin}
        for k in ("plane", "xatt", "xatt0", "claim", "relay", "catalogue", "diag", "reconcile"):
            p = getattr(a, k)
            if p:
                d[k] = _load(p)
        if a.plane:
            d["plane"] = d["plane"] if isinstance(d["plane"], list) else [d["plane"]]
        if a.relay:
            d["relay"] = d["relay"][0] if isinstance(d["relay"], list) else d["relay"]
        if a.probe:
            d["probe"] = _last_json(a.probe) or {}
        for k in ("twin0", "twin1"):
            p = getattr(a, k)
            if p:
                try:
                    got = _load(p)
                    d[k] = got[0] if isinstance(got, list) and got else None
                except (OSError, ValueError):
                    d[k] = None
        for k in ("ps_before", "ps_after"):
            p = getattr(a, k)
            if p:
                d[k] = sorted(ln for ln in _lines(p) if ln.strip())
        for k in ("creates", "net_creates"):
            p = getattr(a, k)
            d[k] = sorted({ln.strip() for ln in _lines(p) if ln.strip()}) if p else []
        return _emit(judge_crash(a.stage, d))
    if a.cmd == "evidence":
        return _emit(evidence(a.runs, [x for x in a.expect.split(",") if x]))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
