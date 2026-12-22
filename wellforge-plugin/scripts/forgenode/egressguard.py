"""The guest-local egress guard (WF-008C, 5.2b remediation; decisions.md D1 amendment 2026-12-22). Linux only, root only.

Why: the rootless runtime's network namespace reaches the outside through slirp4netns, a process of the service identity
in the node's own network namespace. Every outbound connection of every container (by design only the per-run relay has
one) therefore leaves as a socket of the service identity. `--disable-host-loopback` removes only rootlesskit's 10.0.2.2
alias, so the relay could reach the hypervisor's host side (192.168.5.2 under Lima), private networks and metadata
endpoints. The relay's own address policy (egress_relay.FORBIDDEN_V4/V6) refuses them, but a compromised relay process
is not bound by its own policy. The guard enforces the same address policy in the kernel, outside every container:

  table inet wellforge_egress_guard
    output hook: a socket owned by the service uid jumps to `service_identity`; so does a socket carrying CANARY_MARK
                 (only CAP_NET_ADMIN can set a mark: the guard's own behavioural check, never the service identity)
    service_identity: the one verified resolver (RESOLVER, UDP and TCP 53) is accepted; every destination in the relay's
                 forbidden sets (loopback, private, link-local and metadata, CGNAT, documentation, multicast, IPv4-mapped
                 IPv6, ULA, ...) is dropped. A drop in the output hook makes connect() fail with EPERM: no packet leaves.

Verification (`verify`), at apply and then every CHECK_INTERVAL_S by a root timer, all of it fail-closed:
  1. structure: the table, read back with `nft -j`, is exactly the rendered one (chains, hook, policy, rule order, sets);
  2. behaviour: marked sockets to documentation addresses (192.0.2.1, 2001:db8::1, ::ffff:192.0.2.1) fail with EPERM, and
     a marked TCP connect to the resolver succeeds (the exception precedes the drops). No probe targets the host side;
  3. the resolver: /etc/resolv.conf names exactly RESOLVER, and its UDP and TCP listeners belong to systemd-resolved;
  4. every default-route gateway of the node is inside the forbidden sets.
A pass writes a root-owned status (STATUS_DIR, the guard unit's RuntimeDirectory) that the node service requires, fresh and
with this policy's digest, before `ready` and before every dispatch. A failure removes the status and stops the guard unit,
which stops the user manager (dockerd, slirp4netns, every container) and the node service through their dependencies.
"""
from __future__ import annotations

import errno
import hashlib
import ipaddress
import json
import os
import socket
import subprocess
import time

from forgeworker.backends import egress_relay as ER

from .errors import NodeError

TABLE = "wellforge_egress_guard"
FAMILY = "inet"
CHAIN_OUT = "output"
CHAIN_SVC = "service_identity"
SET_V4 = "forbidden_v4"
SET_V6 = "forbidden_v6"
CANARY_MARK = 0x57464701                   # "WFG" 01: set only by the guard's own check (SO_MARK needs CAP_NET_ADMIN)
RESOLVER = "127.0.0.53"                    # the systemd-resolved stub: the one resolver slirp4netns forwards to
RESOLVER_PORT = 53
RESOLVER_COMM = "systemd-resolve"
RESOLVER_USER = "systemd-resolve"
CANARY_TARGETS = (("v4", socket.AF_INET, "192.0.2.1"), ("v6", socket.AF_INET6, "2001:db8::1"),
                  ("v6_mapped", socket.AF_INET6, "::ffff:192.0.2.1"))
CANARY_PORT = 9
CANARY_TIMEOUT_S = 2.0
STATUS_DIR = "/run/wellforge-egress-guard"
STATUS_NAME = "status.json"
STATUS_SCHEMA = 1
CHECK_INTERVAL_S = 5
STATUS_MAX_AGE_S = 20                      # four intervals: a missed timer tick is tolerated, a stopped timer is not
STATUS_MAX_SKEW_S = 5
MAX_STATUS = 64 * 1024
NFT = "/usr/sbin/nft"
SYSTEMCTL = "/usr/bin/systemctl"
GUARD_UNIT = "wellforge-egress-guard.service"
CHECK_UNIT = "wellforge-egress-guard-check.service"
CHECK_TIMER = "wellforge-egress-guard-check.timer"
NODE_UNIT = "wellforge-node.service"
SO_MARK = getattr(socket, "SO_MARK", 36)


def _collapsed(nets):
    return sorted(ipaddress.collapse_addresses(nets), key=lambda n: (int(n.network_address), n.prefixlen))


def forbidden():
    """(v4, v6): the relay's own forbidden sets, collapsed (nft interval sets refuse overlapping elements). One source."""
    return _collapsed(ER.FORBIDDEN_V4), _collapsed(ER.FORBIDDEN_V6)


def _uid(uid):
    if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
        raise NodeError("config_invalid", "the egress guard needs the service uid", "fix the deployment configuration")
    return uid


def ruleset(uid):
    """The nft script, deterministic for one uid. `table` then `delete table` then the definition: one atomic transaction
    that replaces whatever table of that name existed."""
    v4, v6 = forbidden()
    return ("table %(f)s %(t)s\ndelete table %(f)s %(t)s\n"
            "table %(f)s %(t)s {\n"
            "\tset %(s4)s {\n\t\ttype ipv4_addr\n\t\tflags interval\n\t\telements = { %(e4)s }\n\t}\n"
            "\tset %(s6)s {\n\t\ttype ipv6_addr\n\t\tflags interval\n\t\telements = { %(e6)s }\n\t}\n"
            "\tchain %(co)s {\n\t\ttype filter hook output priority filter; policy accept;\n"
            "\t\tmeta skuid %(uid)d counter jump %(cs)s\n"
            "\t\tmeta mark 0x%(mark)08x counter jump %(cs)s\n\t}\n"
            "\tchain %(cs)s {\n"
            "\t\tip daddr %(r)s udp dport %(rp)d counter accept\n"
            "\t\tip daddr %(r)s tcp dport %(rp)d counter accept\n"
            "\t\tip daddr @%(s4)s counter drop\n"
            "\t\tip6 daddr @%(s6)s counter drop\n\t}\n}\n") % {
        "f": FAMILY, "t": TABLE, "s4": SET_V4, "s6": SET_V6, "e4": ", ".join(map(str, v4)), "e6": ", ".join(map(str, v6)),
        "co": CHAIN_OUT, "cs": CHAIN_SVC, "uid": _uid(uid), "mark": CANARY_MARK, "r": RESOLVER, "rp": RESOLVER_PORT}


def policy_digest(uid):
    return hashlib.sha256(ruleset(uid).encode("utf-8")).hexdigest()


# ── 1. structure ─────────────────────────────────────────────────────────────────────────────────────────────────
def expected_rules(uid):
    """{chain: [rule tokens]}: what `nft -j list table` must show, in order."""
    return {CHAIN_OUT: [(("meta", "skuid", "==", uid), ("counter",), ("jump", CHAIN_SVC)),
                        (("meta", "mark", "==", CANARY_MARK), ("counter",), ("jump", CHAIN_SVC))],
            CHAIN_SVC: [(("payload", "ip", "daddr", "==", RESOLVER), ("payload", "udp", "dport", "==", RESOLVER_PORT),
                         ("counter",), ("accept",)),
                        (("payload", "ip", "daddr", "==", RESOLVER), ("payload", "tcp", "dport", "==", RESOLVER_PORT),
                         ("counter",), ("accept",)),
                        (("payload", "ip", "daddr", "==", "@" + SET_V4), ("counter",), ("drop",)),
                        (("payload", "ip6", "daddr", "==", "@" + SET_V6), ("counter",), ("drop",))]}


def _right(v):
    if isinstance(v, str) and v.isdigit():
        return int(v)
    if isinstance(v, str) and v.startswith("0x"):
        try:
            return int(v, 16)
        except ValueError:
            return v
    return v


def _token(expr):
    if not isinstance(expr, dict) or len(expr) != 1:
        return ("unknown", json.dumps(expr, sort_keys=True)[:200])
    (k, v), = expr.items()
    if k == "match" and isinstance(v, dict):
        left, op, right = v.get("left"), v.get("op"), _right(v.get("right"))
        if isinstance(left, dict) and isinstance(left.get("meta"), dict):
            return ("meta", left["meta"].get("key"), op, right)
        if isinstance(left, dict) and isinstance(left.get("payload"), dict):
            p = left["payload"]
            return ("payload", p.get("protocol"), p.get("field"), op, right)
    if k == "counter":
        return ("counter",)
    if k == "jump" and isinstance(v, dict):
        return ("jump", v.get("target"))
    if k in ("accept", "drop"):
        return (k,)
    return ("unknown", json.dumps(expr, sort_keys=True)[:200])


def _elements(elem):
    nets = []
    for e in elem or []:
        if isinstance(e, dict) and "elem" in e:      # {"elem": {"val": ...}} when an element carries a counter or timeout
            e = e["elem"].get("val") if isinstance(e["elem"], dict) else e["elem"]
        if isinstance(e, str):
            nets.append(ipaddress.ip_network(e))
        elif isinstance(e, dict) and "prefix" in e:
            nets.append(ipaddress.ip_network("%s/%d" % (e["prefix"]["addr"], e["prefix"]["len"])))
        elif isinstance(e, dict) and "range" in e:
            a, b = (ipaddress.ip_address(x) for x in e["range"])
            nets.extend(ipaddress.summarize_address_range(a, b))
        else:
            raise ValueError("unrecognised set element %r" % (e,))
    return _collapsed(nets)


def judge_structure(listing, uid):
    """Problems ([] = exact) of `nft -j list table inet wellforge_egress_guard` against the rendered policy."""
    try:
        items = listing["nftables"]
    except (TypeError, KeyError):
        return ["no nftables listing"]
    problems, chains, sets, rules = [], {}, {}, {}
    for it in items:
        if not isinstance(it, dict) or len(it) != 1:
            problems.append("unexpected listing item")
            continue
        (kind, v), = it.items()
        if kind in ("metainfo", "table"):
            continue
        if not isinstance(v, dict) or v.get("table") != TABLE or v.get("family") != FAMILY:
            problems.append("%s outside the guard table" % kind)
            continue
        if kind == "chain":
            chains[v.get("name")] = v
        elif kind == "set":
            sets[v.get("name")] = v
        elif kind == "rule":
            rules.setdefault(v.get("chain"), []).append(tuple(_token(x) for x in v.get("expr") or []))
        else:
            problems.append("unexpected %s in the guard table" % kind)
    if set(chains) != {CHAIN_OUT, CHAIN_SVC}:
        problems.append("chains are %s" % sorted(map(str, chains)))
    out = chains.get(CHAIN_OUT) or {}
    if (out.get("type"), out.get("hook"), out.get("policy")) != ("filter", "output", "accept"):
        problems.append("the output chain is not a filter chain on the output hook with policy accept")
    if out.get("prio") not in (0, "filter"):
        problems.append("the output chain priority is %r" % (out.get("prio"),))
    svc = chains.get(CHAIN_SVC) or {}
    if svc.get("hook") is not None or svc.get("policy") is not None:
        problems.append("the service_identity chain is a base chain")
    want = expected_rules(uid)
    for chain in (CHAIN_OUT, CHAIN_SVC):
        if rules.get(chain, []) != want[chain]:
            problems.append("the %s rules differ from the policy" % chain)
    extra = sorted(set(map(str, rules)) - {CHAIN_OUT, CHAIN_SVC})
    if extra:
        problems.append("rules in unexpected chains %s" % extra)
    v4, v6 = forbidden()
    for name, typ, nets in ((SET_V4, "ipv4_addr", v4), (SET_V6, "ipv6_addr", v6)):
        s = sets.pop(name, None)
        if s is None:
            problems.append("set %s is missing" % name)
            continue
        if s.get("type") != typ or "interval" not in (s.get("flags") or []):
            problems.append("set %s is not an interval set of %s" % (name, typ))
        try:
            got = _elements(s.get("elem"))
        except ValueError as e:
            problems.append("set %s: %s" % (name, e))
            continue
        if got != nets:
            problems.append("set %s differs from the relay's forbidden ranges" % name)
    if sets:
        problems.append("unexpected sets %s" % sorted(map(str, sets)))
    return problems


# ── 2. behaviour ─────────────────────────────────────────────────────────────────────────────────────────────────
def marked_connect(family, addr, port, *, timeout=CANARY_TIMEOUT_S, proto=socket.SOCK_STREAM):
    """One connect() from a socket carrying CANARY_MARK (root: CAP_NET_ADMIN). Returns a word, never raises."""
    try:
        s = socket.socket(family, proto)
    except OSError as e:
        return "no_ipv6" if e.errno == errno.EAFNOSUPPORT else "socket_" + (errno.errorcode.get(e.errno) or "error")
    try:
        try:
            s.setsockopt(socket.SOL_SOCKET, SO_MARK, CANARY_MARK)
        except OSError as e:
            return "mark_" + (errno.errorcode.get(e.errno) or "error")
        s.settimeout(timeout)
        try:
            s.connect((addr, port))
            return "connected"
        except PermissionError:
            return "eperm"
        except socket.timeout:
            return "timeout"
        except OSError as e:
            if e.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL):
                return "no_route"
            if e.errno == errno.ECONNREFUSED:
                return "refused"
            return errno.errorcode.get(e.errno) or "error"
    finally:
        s.close()


def judge_canary(results):
    """results: {name: word}. The IPv4 canary must be EPERM; the IPv6 ones EPERM, or no IPv6 path at all (`no_ipv6`,
    `no_route`: nothing can leave either); the resolver control must connect."""
    problems = []
    for name, _fam, _addr in CANARY_TARGETS:
        got = results.get(name)
        ok = ("eperm",) if name == "v4" else ("eperm", "no_ipv6", "no_route")
        if got not in ok:
            problems.append("canary %s: %s (enforcement must refuse it locally: %s)" % (name, got, "/".join(ok)))
    if results.get("resolver") != "connected":
        problems.append("resolver control: %s (the exception must precede the drops)" % results.get("resolver"))
    return problems


def run_canary(connect=marked_connect):
    out = {name: connect(fam, addr, CANARY_PORT) for name, fam, addr in CANARY_TARGETS}
    out["resolver"] = connect(socket.AF_INET, RESOLVER, RESOLVER_PORT)
    return out


# ── 3. the resolver ──────────────────────────────────────────────────────────────────────────────────────────────
def nameservers(text):
    """The `nameserver` addresses of a resolv.conf, in order. Nothing else of the file is kept (search domains are local
    data and are never recorded)."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            out.append(parts[1])
    return out


def _hex_v4(addr, port):
    return "%s:%04X" % ("".join("%02X" % b for b in reversed(ipaddress.IPv4Address(addr).packed)), port)


def listener_inodes(table_text, *, tcp):
    """Socket inodes bound to RESOLVER:RESOLVER_PORT in a /proc/net/{udp,tcp} table (TCP: LISTEN only)."""
    want, out = _hex_v4(RESOLVER, RESOLVER_PORT), []
    for line in table_text.splitlines()[1:]:
        f = line.split()
        if len(f) >= 10 and f[1] == want and (not tcp or f[3] == "0A"):
            out.append(f[9])
    return out


def judge_resolver(ns, udp_owners, tcp_owners, resolver_uid):
    """ns: the resolv.conf nameservers; *_owners: [(comm, uid)] of the processes holding the listener inodes."""
    problems = []
    if ns != [RESOLVER]:
        problems.append("resolv.conf names %s, not exactly %s" % (ns, RESOLVER))
    for proto, owners in (("udp", udp_owners), ("tcp", tcp_owners)):
        if not owners:
            problems.append("no %s listener on %s:%d" % (proto, RESOLVER, RESOLVER_PORT))
        elif resolver_uid is None or any(o != (RESOLVER_COMM, resolver_uid) for o in owners):
            problems.append("the %s listener on %s:%d is not systemd-resolved's (%s)" % (proto, RESOLVER, RESOLVER_PORT,
                                                                                       sorted(set(owners))))
    return problems


# ── 4. gateways ──────────────────────────────────────────────────────────────────────────────────────────────────
def default_gateways(route_v4, route_v6):
    """Gateways of the default routes in /proc/net/route and /proc/net/ipv6_route (0.0.0.0 / :: = on-link, skipped)."""
    out = []
    for line in route_v4.splitlines()[1:]:
        f = line.split()
        if len(f) >= 3 and f[1] == "00000000" and f[2] != "00000000":
            out.append(str(ipaddress.IPv4Address(bytes(reversed(bytes.fromhex(f[2]))))))
    for line in route_v6.splitlines():
        f = line.split()
        if len(f) >= 5 and f[0] == "0" * 32 and f[1] == "00" and f[4] != "0" * 32:
            out.append(str(ipaddress.IPv6Address(bytes.fromhex(f[4]))))
    return out


def judge_gateways(gateways):
    v4, v6 = forbidden()
    bad = []
    for g in gateways:
        a = ipaddress.ip_address(g)
        if not any(a in n for n in (v4 if a.version == 4 else v6)):
            bad.append(g)
    return ["default gateway %s is outside the forbidden ranges" % g for g in bad]


# ── status ───────────────────────────────────────────────────────────────────────────────────────────────────────
def status_record(uid, now, canary, upstream):
    return {"schema": STATUS_SCHEMA, "result": "enforced", "uid": uid, "policy_digest": policy_digest(uid),
            "resolver": RESOLVER, "verified_at": now, "canary": canary, "resolver_upstream": upstream}


def judge_status(raw, uid, now):
    """None if the node may proceed, else the reason word. `raw`: the status bytes read through config.read_protected."""
    try:
        rec = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return "status_unreadable"
    if not isinstance(rec, dict) or rec.get("schema") != STATUS_SCHEMA or rec.get("result") != "enforced":
        return "status_not_enforced"
    if rec.get("uid") != uid:
        return "status_other_uid"
    if rec.get("policy_digest") != policy_digest(uid):
        return "policy_mismatch"
    at = rec.get("verified_at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return "status_not_enforced"
    if at > now + STATUS_MAX_SKEW_S:
        return "status_from_future"
    if now - at > STATUS_MAX_AGE_S:
        return "status_stale"
    return None


def read_status(now, uid, *, path=None, reader=None):
    """For the node service (no privilege): None, or the reason the guard is not proven."""
    from . import config as CF
    path = path or os.path.join(STATUS_DIR, STATUS_NAME)
    reader = reader or (lambda p: CF.read_protected(p, owners=(0,), max_bytes=MAX_STATUS))
    try:
        raw = reader(path)
    except NodeError as e:
        return "status_missing" if (e.detail or {}).get("reason") == "missing" else "status_unsafe"
    return judge_status(raw, uid, now)


# ── the root side ────────────────────────────────────────────────────────────────────────────────────────────────
class RealHost:
    """Every OS effect of apply/check. Tests replace it."""
    wall = staticmethod(time.time)

    @staticmethod
    def run(argv, data=None):
        p = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")[-2000:]

    @staticmethod
    def read(path):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(1 << 20)

    connect = staticmethod(marked_connect)

    @staticmethod
    def socket_owners(inodes):
        """[(comm, uid)] of every process holding one of the socket inodes (root reads every /proc/<pid>/fd)."""
        want, out = {"socket:[%s]" % i for i in inodes}, []
        if not want:
            return out
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                fds = os.listdir("/proc/%s/fd" % pid)
                hit = any(os.readlink("/proc/%s/fd/%s" % (pid, fd)) in want for fd in fds)
                if not hit:
                    continue
                with open("/proc/%s/comm" % pid, encoding="utf-8") as f:
                    comm = f.read().strip()
                st = os.stat("/proc/%s" % pid)
                out.append((comm, st.st_uid))
            except OSError:
                continue
        return out

    @staticmethod
    def user_uid(name):
        import pwd
        try:
            return pwd.getpwnam(name).pw_uid
        except KeyError:
            return None

    @staticmethod
    def write_status(rec):
        st = os.lstat(STATUS_DIR)                 # the guard unit's RuntimeDirectory: root, 0755, a real directory
        if not os.path.isdir(STATUS_DIR) or os.path.islink(STATUS_DIR) or st.st_uid != 0 or st.st_mode & 0o022:
            raise NodeError("install_unsafe", "the guard status directory is not root-owned", "re-run forge-node install")
        tmp = os.path.join(STATUS_DIR, ".%s.%d" % (STATUS_NAME, os.getpid()))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, (json.dumps(rec, sort_keys=True) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, os.path.join(STATUS_DIR, STATUS_NAME))

    @staticmethod
    def remove_status():
        try:
            os.unlink(os.path.join(STATUS_DIR, STATUS_NAME))
        except FileNotFoundError:
            pass


def verify(host, uid):
    """[] when the guard is enforced and every precondition holds; also returns the evidence (canary, upstream)."""
    problems, evidence = [], {}
    rc, out, err = host.run([NFT, "-j", "list", "table", FAMILY, TABLE])
    if rc != 0:
        problems.append("the guard table is absent (nft rc %d)" % rc)
    else:
        try:
            problems += judge_structure(json.loads(out), uid)
        except ValueError:
            problems.append("nft listing is not JSON")
    evidence["canary"] = run_canary(host.connect)
    problems += judge_canary(evidence["canary"])
    try:
        ns = nameservers(host.read("/etc/resolv.conf"))
        udp = host.socket_owners(listener_inodes(host.read("/proc/net/udp"), tcp=False))
        tcp = host.socket_owners(listener_inodes(host.read("/proc/net/tcp"), tcp=True))
        problems += judge_resolver(ns, udp, tcp, host.user_uid(RESOLVER_USER))
    except OSError as e:
        problems.append("the resolver could not be verified (%s)" % (errno.errorcode.get(e.errno) or "error"))
    try:
        evidence["resolver_upstream"] = [a for a in nameservers(host.read("/run/systemd/resolve/resolv.conf"))
                                         if _is_ip(a)]
    except OSError:
        evidence["resolver_upstream"] = None
    try:
        problems += judge_gateways(default_gateways(host.read("/proc/net/route"), _maybe(host, "/proc/net/ipv6_route")))
    except (OSError, ValueError):
        problems.append("the default gateways could not be read")
    return problems, evidence


def _is_ip(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def _maybe(host, path):
    try:
        return host.read(path)
    except OSError:
        return ""


def fail_closed(host, uid):
    """Remove the status, then stop the guard unit: its dependents (the user manager with dockerd, slirp4netns and every
    container; the node service) stop with it. The explicit stops repeat it in case a dependency was edited."""
    host.remove_status()
    for unit in (NODE_UNIT, "user@%d.service" % uid, GUARD_UNIT):
        host.run([SYSTEMCTL, "stop", "--no-block", unit])


def apply(host, uid, log):
    rc, _out, err = host.run([NFT, "-f", "-"], ruleset(uid).encode("utf-8"))
    if rc != 0:
        log("egress_guard", "refused", "nft_load_failed rc=%d" % rc)
        host.remove_status()
        return False
    return check(host, uid, log, stop_on_failure=False)


def check(host, uid, log, *, stop_on_failure=True):
    problems, evidence = verify(host, uid)
    if problems:
        for p in problems[:20]:
            log("egress_guard", "refused", p)
        if stop_on_failure:
            fail_closed(host, uid)
        else:
            host.remove_status()
        return False
    try:
        host.write_status(status_record(uid, host.wall(), evidence["canary"], evidence.get("resolver_upstream")))
    except (NodeError, OSError):              # the guard unit's RuntimeDirectory is gone (the guard was stopped) or unsafe
        log("egress_guard", "refused", "status_unwritable")
        if stop_on_failure:
            fail_closed(host, uid)
        return False
    log("egress_guard", "ok", "enforced policy %s" % policy_digest(uid)[:16])
    return True
