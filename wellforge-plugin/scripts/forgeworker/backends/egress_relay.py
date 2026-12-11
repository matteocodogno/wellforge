"""The controlled-egress relay and forwarder (WF-008C T3; spec US-3, AC-2.2, AC-2.3; plan §3, §4).

This is TRUSTED code, shipped as data by the control plane. It runs inside a container as
`python3 -I -S -c <this source> MODE CHALLENGE CONFIG_JSON`, exactly as `probe_script.py` does, and it can also be imported
by the test suite. Standard library only. It reads no environment.

Modes:

* `relay` serves `/egress/relay.sock`, a Unix socket in a run-owned tmpfs volume. The relay is the ONLY component of a run
  with an external interface. It accepts one thing: `CONNECT <exact allowed host>:443 HTTP/1.1`. It then reads the TLS
  ClientHello and requires its SNI to equal that host. It resolves the host ONCE, refuses if any answer is not a global
  address, and connects only to the vetted addresses. It splices bytes and never terminates TLS.
* `forward` runs inside the worker's pod (network namespace `lo` only). It listens on `127.0.0.1:3128` and splices each
  connection to the relay socket. It parses nothing.

Both modes print one readiness line, `{"challenge", "mode", "binding_digest", "policy_digest", "obs"}`, before they serve.
The relay then prints one JSON line per connection with exactly the fields `host`, `port`, `decision`, `reason`, `up`,
`down` and `ms`. These lines never contain header values, request bodies, protocol bytes or credentials.

There is deliberately nothing else: no plain-HTTP forwarding, no keep-alive, no chunking, no proxy authentication, no
cache, no DNS server. If this file ever needs more protocol than the CONNECT head and a read-only ClientHello walk, stop
and re-evaluate a mature proxy (decision D2).
"""
import errno
import ipaddress
import json
import os
import re
import select
import socket
import sys
import threading
import time

SOCKET_PATH = "/egress/relay.sock"
LISTEN_ADDR = ("127.0.0.1", 3128)
HEAD_MAX = 8192
HEADERS_MAX = 32
HEAD_DEADLINE_S = 10.0
CH_MAX = 16384
CH_DEADLINE_S = 10.0
RESOLVE_TIMEOUT_S = 5.0
CONNECT_TIMEOUT_S = 10.0
IDLE_S = 300.0
TOTAL_S = 3600.0
BUF = 65536
MAX_CONN = 32
MAX_RESOLVERS = 32
PORTS = (443,)
MAX_TTL_S = 7 * 24 * 3600
ECH_EXT = 0xFE0D
SNI_EXT = 0x0000

FORBIDDEN_V4 = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "255.255.255.255/32"))
FORBIDDEN_V6 = tuple(ipaddress.ip_network(n) for n in (
    "::/128", "::1/128", "::/96", "::ffff:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48", "100::/64", "2001::/32", "2001:db8::/32",
    "2002::/16", "3fff::/20", "5f00::/16", "::ffff:0:0:0/96", "fc00::/7", "fd7a:115c:a1e0::/48", "fe80::/10", "fec0::/10", "ff00::/8"))

_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_REQUEST_LINE = re.compile(rb"([A-Z]{1,16}) ([\x21-\x7e]{1,300}) HTTP/1\.1\Z")
_HEADER = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}:[ \t]*[\x20-\x7e\t]{0,2048}\Z")
_PORT = re.compile(r"[1-9][0-9]{0,4}\Z")
_STATUS = {400: b"Bad Request", 403: b"Forbidden", 405: b"Method Not Allowed", 408: b"Request Timeout", 502: b"Bad Gateway",
           503: b"Service Unavailable"}


# ── pure decisions (pinned by the suite; the mutants target these) ─────────────────────────────────────────────────
def canonical_host(text):
    """The canonical form of an exact hostname, or None. Lowercase LDH labels, >= 2 labels, <= 253 characters, no trailing dot,
    no empty label, a TLD that is not all-numeric, not parseable as an IP address. (Pinned: identical in egress.py and egress_relay.py.)"""
    if not isinstance(text, str) or not text or len(text) > 253 or not text.isascii():
        return None
    host = text.lower()
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.match(lab) for lab in labels) or labels[-1].isdigit():
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    return host


def in_forbidden_ranges(addr):
    """The explicit table alone (independent of the running Python's `is_global` table, which differs between versions)."""
    nets = FORBIDDEN_V4 if addr.version == 4 else FORBIDDEN_V6
    return any(addr in n for n in nets)


def address_allowed(text):
    """True only for a global unicast address outside every forbidden range. IPv4-mapped/translated/embedded IPv6 forms are
    refused outright, never unwrapped. A scoped or unparseable address is refused."""
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return False
    if in_forbidden_ranges(addr):
        return False
    return bool(addr.is_global) and not addr.is_multicast


class Reject(Exception):
    """A refusal: `status` is the HTTP status to answer (None: close without answering), `reason` the log reason."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


def parse_head(head, allowed):
    """`head` is the request head WITHOUT the final CRLFCRLF. Returns the canonical host (port is 443) or raises `Reject`."""
    if len(head) > HEAD_MAX or b"\0" in head:
        raise Reject(400, "head_invalid")
    lines = head.split(b"\r\n")
    if any(b"\r" in ln or b"\n" in ln for ln in lines):
        raise Reject(400, "bare_cr_lf")
    m = _REQUEST_LINE.match(lines[0])
    if not m:
        raise Reject(400, "request_line")
    if m.group(1) != b"CONNECT":
        raise Reject(405, "method")
    headers = lines[1:]
    if len(headers) > HEADERS_MAX:
        raise Reject(400, "too_many_headers")
    for h in headers:
        if not _HEADER.match(h):
            raise Reject(400, "header_syntax")
        name = h.split(b":", 1)[0].lower()
        if name in (b"content-length", b"transfer-encoding"):
            raise Reject(400, "body_header")
    target = m.group(2).decode("ascii")
    host, sep, port = target.rpartition(":")
    if not sep or not host:
        raise Reject(400, "target")
    if not _PORT.match(port):
        raise Reject(400, "port_syntax")
    if host.startswith("[") or _is_ip(host):
        raise Reject(403, "ip_literal")
    canon = canonical_host(host)
    if canon is None or canon not in allowed:
        raise Reject(403, "host_denied")
    if int(port) not in PORTS:
        raise Reject(403, "port_denied")
    return canon


def _is_ip(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def clienthello_sni(buf):
    """Walk the TLS records at the start of `buf`. Returns None while more bytes are needed, else the SNI host name (str) of a
    well-formed ClientHello. Raises `Reject(None, reason)` for anything malformed, oversized or unsupported."""
    hs, pos, records = bytearray(), 0, 0
    while True:
        if len(buf) - pos < 5:
            if pos + 5 > CH_MAX + 64:
                raise Reject(None, "ch_too_large")
            return None
        ctype, major, minor, length = buf[pos], buf[pos + 1], buf[pos + 2], int.from_bytes(buf[pos + 3:pos + 5], "big")
        if ctype != 22:
            raise Reject(None, "ch_not_handshake")
        if major != 3 or minor not in (1, 2, 3):
            raise Reject(None, "ch_record_version")
        if length < 1 or length > 16384:
            raise Reject(None, "ch_record_length")
        records += 1
        if records > 16:
            raise Reject(None, "ch_too_many_records")
        if len(buf) - pos - 5 < length:
            if pos + 5 + length > CH_MAX + 64:
                raise Reject(None, "ch_too_large")
            return None
        hs += buf[pos + 5:pos + 5 + length]
        pos += 5 + length
        if len(hs) >= 4:
            if hs[0] != 1:
                raise Reject(None, "ch_not_clienthello")
            body_len = int.from_bytes(hs[1:4], "big")
            if body_len > CH_MAX - 4 or body_len < 38:
                raise Reject(None, "ch_length")
            if len(hs) > 4 + body_len:
                raise Reject(None, "ch_trailing")
            if len(hs) == 4 + body_len:
                return _parse_clienthello(bytes(hs[4:]))
        if len(hs) > CH_MAX:
            raise Reject(None, "ch_too_large")


def _parse_clienthello(b):
    p = 0

    def take(n):
        nonlocal p
        if n < 0 or p + n > len(b):
            raise Reject(None, "ch_truncated")
        out = b[p:p + n]
        p += n
        return out
    version = int.from_bytes(take(2), "big")
    if version not in (0x0301, 0x0302, 0x0303):
        raise Reject(None, "ch_version")
    take(32)
    sid = take(1)[0]
    if sid > 32:
        raise Reject(None, "ch_session_id")
    take(sid)
    cs = int.from_bytes(take(2), "big")
    if cs < 2 or cs % 2:
        raise Reject(None, "ch_cipher_suites")
    take(cs)
    comp = take(1)[0]
    if comp < 1:
        raise Reject(None, "ch_compression")
    take(comp)
    if p == len(b):
        raise Reject(None, "sni_missing")
    ext_total = int.from_bytes(take(2), "big")
    if ext_total != len(b) - p:
        raise Reject(None, "ch_extensions_length")
    seen, sni = set(), None
    while p < len(b):
        etype = int.from_bytes(take(2), "big")
        elen = int.from_bytes(take(2), "big")
        data = take(elen)
        if etype in seen:
            raise Reject(None, "ch_duplicate_extension")
        seen.add(etype)
        if etype == ECH_EXT:
            raise Reject(None, "ech")
        if etype == SNI_EXT:
            sni = _parse_sni(data)
    if sni is None:
        raise Reject(None, "sni_missing")
    return sni


def _parse_sni(d):
    if len(d) < 2 or int.from_bytes(d[0:2], "big") != len(d) - 2:
        raise Reject(None, "sni_list_length")
    q, names = 2, []
    while q < len(d):
        if q + 3 > len(d):
            raise Reject(None, "sni_truncated")
        ntype, nlen = d[q], int.from_bytes(d[q + 1:q + 3], "big")
        q += 3
        if q + nlen > len(d) or nlen == 0:
            raise Reject(None, "sni_truncated")
        names.append((ntype, d[q:q + nlen]))
        q += nlen
    if len(names) != 1 or names[0][0] != 0:
        raise Reject(None, "sni_not_single_host_name")
    try:
        return names[0][1].decode("ascii")
    except UnicodeDecodeError:
        raise Reject(None, "sni_not_ascii") from None


def sni_matches(sni, host):
    return canonical_host(sni) == host


def vet_addresses(addrs):
    """The ordered, de-duplicated addresses to connect to, or `Reject(403, ...)` when there is none or ANY is forbidden."""
    out = []
    for a in addrs:
        if a not in out:
            out.append(a)
    if not out:
        raise Reject(502, "resolve_empty")
    if not all(address_allowed(a) for a in out):
        raise Reject(403, "forbidden_address")
    return out


def check_config(cfg):
    """The relay's configuration from the control plane: canonical hosts, ports [443], the two digests, and `ttl_s` (the process exits
    at start + ttl_s, whatever happens to the controller). Anything else: ValueError."""
    if not isinstance(cfg, dict) or set(cfg) != {"hosts", "ports", "policy_digest", "binding_digest", "ttl_s"}:
        raise ValueError("config keys")
    if isinstance(cfg["ttl_s"], bool) or not isinstance(cfg["ttl_s"], int) or not 1 <= cfg["ttl_s"] <= MAX_TTL_S:
        raise ValueError("config ttl_s")
    hosts = cfg["hosts"]
    if not isinstance(hosts, list) or not hosts or len(hosts) > 16 or any(canonical_host(h) != h for h in hosts) or len(set(hosts)) != len(hosts):
        raise ValueError("config hosts")
    if cfg["ports"] != list(PORTS):
        raise ValueError("config ports")
    if not all(isinstance(cfg[k], str) and _HEX64.match(cfg[k]) for k in ("policy_digest", "binding_digest")):
        raise ValueError("config digests")
    return frozenset(hosts)


# ── I/O ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def response(status):
    return b"HTTP/1.1 %d %s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n" % (status, _STATUS.get(status, b"Error"))


def read_until(sock, buf, done, limit, deadline, clock=time.monotonic, answer=True):
    """Read into `buf` until `done(buf)` is truthy (returned), `limit` bytes (`too_large`), the deadline (`timeout`) or EOF (`eof`).
    `answer=False` (after the 200): a refusal closes without an HTTP answer."""
    while True:
        r = done(buf)
        if r:
            return r
        if len(buf) > limit:
            raise Reject(400 if answer else None, "too_large")
        left = deadline - clock()
        if left <= 0:
            raise Reject(408 if answer else None, "timeout")
        ready, _, _ = select.select([sock], [], [], left)
        if not ready:
            continue
        data = sock.recv(min(4096, limit + 1 - len(buf)) or 1)
        if not data:
            raise Reject(None, "eof")
        buf += data


def splice(a, b, *, idle_s=IDLE_S, total_s=TOTAL_S, clock=time.monotonic):
    """Copy bytes both ways with half-close, a fixed buffer per read, an idle and a total bound. Returns (a->b, b->a) byte counts."""
    counts = {a: 0, b: 0}
    peer = {a: b, b: a}
    open_ = [a, b]
    end = clock() + total_s
    for s in (a, b):
        s.settimeout(idle_s)
    while open_:
        left = min(idle_s, end - clock())
        if left <= 0:
            break
        ready, _, _ = select.select(open_, [], [], left)
        if not ready:
            break
        for s in ready:
            try:
                data = s.recv(BUF)
            except OSError:
                data = b""
            if not data:
                open_.remove(s)
                try:
                    peer[s].shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                continue
            try:
                peer[s].sendall(data)
            except OSError:
                return counts[a], counts[b]
            counts[s] += len(data)
    return counts[a], counts[b]


def default_resolver(host, timeout=RESOLVE_TIMEOUT_S, slots=None):
    """One `getaddrinfo` in a helper thread, bounded by `timeout` and by `slots` (a semaphore of resolver threads)."""
    if slots is not None and not slots.acquire(blocking=False):
        raise Reject(503, "resolver_busy")
    box = {}

    def run():
        try:
            # the absolute name: no resolv.conf `search`/`ndots` expansion can turn the host into another name
            box["r"] = [ai[4][0] for ai in socket.getaddrinfo(host + ".", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)]
        except OSError:
            box["r"] = []
        finally:
            if slots is not None:
                slots.release()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if "r" not in box:
        raise Reject(502, "resolve_timeout")
    return box["r"]


def default_connector(ip, port, timeout=CONNECT_TIMEOUT_S):
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
    except OSError:
        s.close()
        raise
    return s


class Relay:
    """One relay: `handle(conn)` serves one client connection to completion. `resolver(host) -> [ip]` and
    `connector(ip, port) -> socket` are the test seam; production uses the defaults."""

    def __init__(self, allowed, *, resolver=None, connector=None, log=None, clock=time.monotonic, head_deadline_s=HEAD_DEADLINE_S,
                 ch_deadline_s=CH_DEADLINE_S, idle_s=IDLE_S, total_s=TOTAL_S, max_conn=MAX_CONN):
        self.allowed = frozenset(allowed)
        self._slots = threading.BoundedSemaphore(MAX_RESOLVERS)
        self.resolver = resolver or (lambda h: default_resolver(h, slots=self._slots))
        self.connector = connector or default_connector
        self.log = log or (lambda rec: None)
        self.clock = clock
        self.head_deadline_s, self.ch_deadline_s, self.idle_s, self.total_s = head_deadline_s, ch_deadline_s, idle_s, total_s
        self.conns = threading.BoundedSemaphore(max_conn)

    def admit(self, conn):
        """Admission control: a slot or `503` and close. Returns True when the caller must run `handle` (and release)."""
        if self.conns.acquire(blocking=False):
            return True
        try:
            conn.settimeout(2.0)
            conn.sendall(response(503))
        except OSError:
            pass
        self._log("invalid", 0, "overloaded", "max_connections", 0, 0, self.clock())
        _close(conn)
        return False

    def release(self):
        self.conns.release()

    def _log(self, host, port, decision, reason, up, down, t0):
        self.log({"host": host, "port": port, "decision": decision, "reason": reason, "up": up, "down": down,
                  "ms": int((self.clock() - t0) * 1000)})

    def handle(self, conn):
        t0, host, upstream = self.clock(), "invalid", None
        try:
            buf = bytearray()
            end = read_until(conn, buf, lambda b: b.find(b"\r\n\r\n") + 1, HEAD_MAX + 4, t0 + self.head_deadline_s, self.clock)
            head, rest = bytes(buf[:end - 1]), bytearray(buf[end + 3:])
            host = parse_head(head, self.allowed)
            addrs = vet_addresses(self.resolver(host))
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            sni = read_until(conn, rest, _sni_or_none, CH_MAX + 64, self.clock() + self.ch_deadline_s, self.clock, answer=False)
            if not sni_matches(sni, host):
                raise Reject(None, "sni_mismatch")
            for ip in addrs:
                try:
                    upstream = self.connector(ip, 443)
                    break
                except OSError:
                    continue
            if upstream is None:
                raise Reject(None, "connect_failed")
            upstream.sendall(bytes(rest))
            up, down = splice(conn, upstream, idle_s=self.idle_s, total_s=self.total_s, clock=self.clock)
            self._log(host, 443, "allowed", "spliced", up + len(rest), down, t0)
        except Reject as r:
            if r.status is not None:
                try:
                    conn.sendall(response(r.status))
                except OSError:
                    pass
            decision = "denied" if r.status in (403, 405) or r.reason in ("sni_mismatch", "ech", "sni_missing") else \
                ("failed" if r.reason in ("connect_failed", "resolve_empty", "resolve_timeout", "eof", "timeout") else "malformed")
            self._log(host, 443 if host != "invalid" else 0, decision, r.reason, 0, 0, t0)
        except OSError as e:
            self._log(host, 443 if host != "invalid" else 0, "failed", "os_%s" % errno.errorcode.get(e.errno, "error"), 0, 0, t0)
        finally:
            _close(conn)
            if upstream is not None:
                _close(upstream)


def _sni_or_none(b):
    return clienthello_sni(bytes(b))


def _close(s):
    try:
        s.close()
    except OSError:
        pass


# ── the processes ──────────────────────────────────────────────────────────────────────────────────────────────────
def _status():
    out = {}
    try:
        with open("/proc/self/status", "rb") as f:
            for line in f.read(65536).decode("utf-8", "replace").splitlines():
                k, _, v = line.partition(":")
                if k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "NoNewPrivs", "Seccomp"):
                    out[k] = v.strip()
    except OSError:
        pass
    return out


def _read(path, limit=65536):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def _root_write():
    path = "/wf-egress-%d" % os.getpid()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as e:
        return e.errno
    os.close(fd)
    os.unlink(path)
    return 0


def _num(text):
    text = (text or "").strip()
    return int(text) if text.isdigit() else (text or None)


def _expire(ttl_s):
    """The hard lifetime: at start + ttl_s the process exits, closing every connection (the controller may be gone)."""
    def run():
        time.sleep(ttl_s)
        os._exit(0)
    threading.Thread(target=run, daemon=True).start()


def _emit(lock, obj):
    with lock:
        sys.stdout.write(json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def _ready(lock, challenge, mode, cfg):
    ns = [ln.split()[1] for ln in (_read("/etc/resolv.conf", 8192) or "").splitlines() if ln.startswith("nameserver") and len(ln.split()) > 1]
    _emit(lock, {"challenge": challenge, "mode": mode, "binding_digest": cfg["binding_digest"], "policy_digest": cfg["policy_digest"],
                 "obs": {"uid": os.getuid(), "gid": os.getgid(), "euid": os.geteuid(), "groups": sorted(os.getgroups()), "status": _status(),
                         "root_write_errno": _root_write(), "pids_max": _num(_read("/sys/fs/cgroup/pids.max", 64)),
                         "memory_max": _num(_read("/sys/fs/cgroup/memory.max", 64)), "ttl_s": cfg["ttl_s"], "nameservers": ns[:8]}})


def serve_relay(cfg, challenge, *, path=SOCKET_PATH):
    allowed = check_config(cfg)
    lock = threading.Lock()
    relay = Relay(allowed, log=lambda rec: _emit(lock, rec))
    os.umask(0o077)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)                    # a fresh tmpfs volume: an existing path is an error, never unlinked
    srv.listen(64)
    _expire(cfg["ttl_s"])
    _ready(lock, challenge, "relay", cfg)
    _accept_loop(srv, relay.admit, relay.handle, relay.release)


def serve_forward(cfg, challenge, *, listen=LISTEN_ADDR, path=SOCKET_PATH):
    check_config(cfg)
    lock = threading.Lock()
    slots = threading.BoundedSemaphore(MAX_CONN)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(listen)
    srv.listen(MAX_CONN)
    _expire(cfg["ttl_s"])
    _ready(lock, challenge, "forward", cfg)

    def admit(conn):
        if slots.acquire(blocking=False):
            return True
        _close(conn)
        return False

    def handle(conn):
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.settimeout(CONNECT_TIMEOUT_S)
            up.connect(path)
            splice(conn, up)
        except OSError:
            pass
        finally:
            _close(up)
            _close(conn)
    _accept_loop(srv, admit, handle, slots.release)


def _accept_loop(srv, admit, handle, release):
    while True:
        try:
            conn, _ = srv.accept()
        except OSError as e:
            if e.errno in (errno.EINTR, errno.ECONNABORTED, errno.EMFILE, errno.ENFILE):
                time.sleep(0.05)
                continue
            raise
        if not admit(conn):
            continue

        def run(c=conn):
            try:
                handle(c)
            finally:
                release()
        threading.Thread(target=run, daemon=True).start()


def main(argv):
    if len(argv) != 3 or argv[0] not in ("relay", "forward"):
        sys.stderr.write("usage: egress_relay.py relay|forward CHALLENGE CONFIG_JSON\n")
        return 64
    mode, challenge = argv[0], argv[1]
    try:
        cfg = json.loads(argv[2])
        check_config(cfg)
    except ValueError as e:
        sys.stderr.write("egress: invalid configuration (%s)\n" % e)
        return 65
    (serve_relay if mode == "relay" else serve_forward)(cfg, challenge)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
