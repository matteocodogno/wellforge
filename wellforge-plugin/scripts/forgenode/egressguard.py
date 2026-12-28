"""The guest-local egress guard (WF-008C, 5.2b remediation; decisions.md D1 amendment 2026-12-22). Linux only, root only.

Why: the rootless runtime's network namespace reaches the outside through slirp4netns, a process of the service identity
in the node's own network namespace. Every outbound connection of every container (by design only the per-run relay has
one) therefore leaves as a socket of the service identity. `--disable-host-loopback` removes only rootlesskit's 10.0.2.2
alias, so the relay could reach the hypervisor's host side (192.168.5.2 under Lima), private networks and metadata
endpoints. The relay's own address policy (egress_relay.FORBIDDEN_V4/V6) refuses them, but a compromised relay process
is not bound by its own policy. The guard enforces the same address policy in the kernel, outside every container:

  table inet wellforge_egress_guard
    output hook: a socket owned by the service uid or one of its subordinate uids jumps to `service_identity`; a socket
                 carrying CANARY_MARK (only CAP_NET_ADMIN can set a mark: the guard's own check) jumps to `canary`
    service_identity (and `canary`, the same rules): the one verified resolver (RESOLVER, UDP 53 only: TCP is not
                 needed and stays dropped) is accepted; every local address of the node (fib type local, broadcast,
                 anycast, multicast) is dropped; every destination in the relay's
                 forbidden sets (loopback, private, link-local and metadata, CGNAT, documentation, multicast, IPv4-mapped
                 IPv6, ULA, ...) is dropped. A drop in the output hook makes connect() fail with EPERM: no packet leaves.

Verification (`verify`), at apply and then every CHECK_INTERVAL_S by a root timer, all of it fail-closed:
  1. structure: the table, read back with `nft -j`, is exactly the rendered one (chains, hook, policy, rule order, sets);
  2. behaviour, proven by counters: marked UDP datagrams (the `canary` chain, an exact copy of `service_identity`, so the
     service identity's counters count only its own sockets) to documentation addresses (192.0.2.1, ::ffff:192.0.2.1,
     2001:db8::1) and to the node's own loopback (127.0.0.1, ::1) are refused with EPERM AND counted by the matching rule;
     a marked UDP DNS query for `localhost` to the resolver is answered and counted by the accept; a marked TCP connect to
     the resolver does not connect (a dropped TCP connect() times out on Linux 6.8: UDP is the EPERM proof). No probe
     targets the host side;
  2b. at apply only, with the node stopped (a service-identity process beside a running node would trip its A20 guard):
     an unmarked UDP datagram sent as the service uid and as both ends of its subordinate range is refused and counted by
     `service_identity` (the real dispatch, not the canary's); logged as `uid_probe` (the status is rewritten every check);
  3. the resolver: /etc/resolv.conf names exactly RESOLVER, its UDP and TCP listeners belong to systemd-resolved, it has
     upstream servers, and LLMNR and mDNS are off globally and per link (the guard's drop-in RESOLVED_DROPIN: resolved
     sends those itself, to the local link, outside the guard's view);
  4. every default-route gateway of the node is inside the forbidden sets; the account's subordinate uids are in the
     guarded range.
One failed check is re-checked once after CHECK_RETRY_S. A pass writes a root-owned status (STATUS_DIR, the guard unit's
RuntimeDirectory; no addresses beyond the policy's) that the node service requires, fresh and with this policy's digest,
before `ready` and before every dispatch. A failure re-loads the ruleset (enforcement back at once), removes the status and
stops the node, the user manager (dockerd, slirp4netns, every container) and the guard unit.
Not IP, so not here: AF_VSOCK to the hypervisor. Containers cannot open it (Docker's default seccomp profile refuses the
family, verified on Linux 6.8 / Docker 29); G1 probes it from the relay and the worker.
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

from . import identity as ID
from .errors import NodeError

TABLE = "wellforge_egress_guard"
FAMILY = "inet"
CHAIN_OUT = "output"
CHAIN_SVC = "service_identity"
CHAIN_CANARY = "canary"
SET_V4 = "forbidden_v4"
SET_V6 = "forbidden_v6"
CANARY_MARK = 0x57464701                   # "WFG" 01: set only by the guard's own check (SO_MARK needs CAP_NET_ADMIN)
RESOLVER = "127.0.0.53"                    # the systemd-resolved stub: the one resolver slirp4netns forwards to
RESOLVER_PORT = 53
RESOLVER_COMM = "systemd-resolve"
RESOLVER_USER = "systemd-resolve"
CANARY_PORT = 9
CANARY_TIMEOUT_S = 2.0
STATUS_DIR = "/run/wellforge-egress-guard"
STATUS_NAME = "status.json"
STATUS_SCHEMA = 1
CHECK_INTERVAL_S = 5
STATUS_MAX_AGE_S = 20                      # four intervals: a missed timer tick is tolerated, a stopped timer is not
STATUS_MAX_SKEW_S = 5
APPLY_ATTEMPTS = 12                        # with APPLY_RETRY_S: up to a minute for the resolver at boot
APPLY_RETRY_S = 5
MAX_STATUS = 64 * 1024
NFT = "/usr/sbin/nft"
SYSTEMCTL = "/usr/bin/systemctl"
GUARD_UNIT = "wellforge-egress-guard.service"
CHECK_UNIT = "wellforge-egress-guard-check.service"
CHECK_TIMER = "wellforge-egress-guard-check.timer"
NODE_UNIT = "wellforge-node.service"
# Durable fail-closed (WF-008C §7.60). A loss found by a check writes this root-owned marker BEFORE anything is stopped; while
# it exists no check, apply or boot re-arms the guard, and the node refuses (read_status). Only `forge-node egress-guard
# recover` (root) clears it, after re-loading and fully verifying enforcement. /var/lib: it survives a reboot. World-readable
# (0755/0644) so the node service can see it; it carries a reason word and a time, never an address.
MARKER_DIR = "/var/lib/wellforge-egress-guard"
MARKER_NAME = "failed-closed.json"
MARKER_SCHEMA = 1
MAX_MARKER = 4096
# The stop jobs are irreversible: a later transaction (the timer's next check start, which verifies the guard active through
# Requisite=) can no longer cancel the pending guard stop, as it did on the installed node (§7.59: the guard stayed active).
STOP_JOB_MODE = "--job-mode=replace-irreversibly"
# The service identity's user manager only (never the user@ template): enough for rootless dockerd, containerd and
# rootlesskit to stop on SIGTERM before systemd kills them (the distro's 5 s left rootlesskit and slirp4netns running).
USER_STOP_TIMEOUT_S = 30
# systemd parses every drop-in of a unit in FILENAME order, whatever its directory (systemd.unit(5)): the name must sort
# after the distribution's own user@.service.d/timeout.conf (Ubuntu: TimeoutStopSec=5s), or that file wins. "50-..." did
# not (found on the installed node: TimeoutStopUSec stayed 5s); the G1 guard phase asserts the effective value.
USER_STOP_DROPIN_NAME = "zz-wellforge-stop-timeout.conf"
USER_STOP_DROPIN_TEXT = ("# Managed by forge-node install (WF-008C): the WellForge service identity's user manager only.\n"
                         "[Service]\nTimeoutStopSec=%ds\n" % USER_STOP_TIMEOUT_S)


def user_stop_dropin(uid):
    """The drop-in's path, for user@<uid>.service alone."""
    return "/etc/systemd/system/user@%d.service.d/%s" % (int(uid), USER_STOP_DROPIN_NAME)


# WF-008C §7.63/§7.64: the service identity's runtime directory (/run/user/<uid>) is part of the guard. A guard restart (or
# stop, fail-closed included) stops user@<uid> and then user-runtime-dir@<uid> (user@ is ordered after it), and the next
# start creates a FRESH runtime directory before the user manager starts. A user manager restarted on its predecessor's
# runtime directory hung 90 s on the distribution's socket units and failed (CI run 51291075592). Nothing is deleted by
# hand: systemd's own user-runtime-dir@ removes the directory when it stops. This uid only, never the template.
RUNTIME_DIR_DROPIN_NAME = "zz-wellforge-guard.conf"
RUNTIME_DIR_DROPIN_TEXT = ("# Managed by forge-node install (WF-008C): the WellForge service identity's runtime directory only.\n"
                           "[Unit]\nPartOf=%s\n" % GUARD_UNIT)


def runtime_dir_unit(uid):
    return "user-runtime-dir@%d.service" % int(uid)


def runtime_dir_dropin(uid):
    """The drop-in's path, for user-runtime-dir@<uid>.service alone."""
    return "/etc/systemd/system/%s.d/%s" % (runtime_dir_unit(uid), RUNTIME_DIR_DROPIN_NAME)
SO_MARK = getattr(socket, "SO_MARK", 36)


def _collapsed(nets):
    return sorted(ipaddress.collapse_addresses(nets), key=lambda n: (int(n.network_address), n.prefixlen))


# The relay refuses `not is_global` on top of its explicit tables; the guard cannot ask Python at packet time, so it carries
# the one non-global block the explicit tables miss: IANA's 2001::/23 special-purpose block, minus the sub-ranges IANA marks
# globally reachable (RFC 6890 registry: TEREDO is already 2001::/32 in the relay's table; 2001:1::1, 2001:1::2, 2001:3::/32,
# 2001:4:112::/48, 2001:20::/28, 2001:30::/28 stay reachable, as on the relay). Literal, so the policy digest does not depend
# on the interpreter's own is_global table. The relay's FORBIDDEN_V6 is not changed.
GUARD_SPECIAL_V6 = "2001::/23"
GUARD_SPECIAL_V6_GLOBAL = ("2001:1::1/128", "2001:1::2/128", "2001:3::/32", "2001:4:112::/48", "2001:20::/28", "2001:30::/28")


def _guard_extra_v6():
    rest = [ipaddress.ip_network(GUARD_SPECIAL_V6)]
    for keep in map(ipaddress.ip_network, GUARD_SPECIAL_V6_GLOBAL):
        nxt = []
        for net in rest:
            nxt.extend(net.address_exclude(keep) if keep.subnet_of(net) else [net])
        rest = nxt
    return tuple(rest)


def forbidden():
    """(v4, v6): the relay's own forbidden sets (one source), plus the guard-only non-global 2001::/23 remainder, collapsed
    (nft interval sets refuse overlapping elements)."""
    return _collapsed(ER.FORBIDDEN_V4), _collapsed(ER.FORBIDDEN_V6 + _guard_extra_v6())


def _uid(uid):
    if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
        raise NodeError("config_invalid", "the egress guard needs the service uid", "fix the deployment configuration")
    ID.subid_range(uid)                          # the service uid must be one the installer assigns (it has a subid range)
    return uid


# the guest's own addresses (any address the kernel delivers locally, not only 127/8), broadcast, anycast and multicast:
# dropped after the resolver accept, so a global address of the node itself is never reachable either (security review M2)
FIB_TYPES = ("anycast", "broadcast", "local", "multicast")


def _policy_rules():
    """The policy chain's rules, the same in `service_identity` and `canary` (the canary's own copy keeps its packets out of
    the service identity's counters, QE B1): the resolver over UDP only, then the drops."""
    return ("\t\tip daddr %(r)s udp dport %(rp)d counter accept\n"
            "\t\tfib daddr type { %(fib)s } counter drop\n"
            "\t\tip daddr @%(s4)s counter drop\n"
            "\t\tip6 daddr @%(s6)s counter drop\n")


def ruleset(uid):
    """The nft script, deterministic for one uid. `table` then `delete table` then the definition: one atomic transaction
    that replaces whatever table of that name existed."""
    v4, v6 = forbidden()
    return ("table %(f)s %(t)s\ndelete table %(f)s %(t)s\n"
            "table %(f)s %(t)s {\n"
            "\tset %(s4)s {\n\t\ttype ipv4_addr\n\t\tflags interval\n\t\telements = { %(e4)s }\n\t}\n"
            "\tset %(s6)s {\n\t\ttype ipv6_addr\n\t\tflags interval\n\t\telements = { %(e6)s }\n\t}\n"
            "\tchain %(co)s {\n\t\ttype filter hook output priority filter; policy accept;\n"
            "\t\tmeta skuid { %(uid)d, %(slo)d-%(shi)d } counter jump %(cs)s\n"
            "\t\tmeta mark 0x%(mark)08x counter jump %(cc)s\n\t}\n"
            "\tchain %(cs)s {\n" + _policy_rules() + "\t}\n"
            "\tchain %(cc)s {\n" + _policy_rules() + "\t}\n}\n") % {
        "f": FAMILY, "t": TABLE, "s4": SET_V4, "s6": SET_V6, "e4": ", ".join(map(str, v4)), "e6": ", ".join(n.exploded for n in v6),
        "co": CHAIN_OUT, "cs": CHAIN_SVC, "cc": CHAIN_CANARY, "uid": _uid(uid), "mark": CANARY_MARK, "r": RESOLVER,
        "rp": RESOLVER_PORT, "slo": ID.subid_range(uid)[0], "shi": ID.subid_range(uid)[1], "fib": ", ".join(FIB_TYPES)}


# IPv6 elements are rendered exploded: str() of an IPv4-mapped network changed between Python 3.12 (::ffff:0:0/96) and
# 3.13 (::ffff:0.0.0.0/96), and the digest must not depend on the interpreter that renders it (found on a 3.12 kernel run)
def policy_digest(uid):
    return hashlib.sha256(ruleset(uid).encode("utf-8")).hexdigest()


# ── 1. structure ─────────────────────────────────────────────────────────────────────────────────────────────────
def expected_rules(uid):
    """{chain: [rule tokens]}: what `nft -j list table` must show, in order."""
    lo, hi = ID.subid_range(uid)
    policy = [(("payload", "ip", "daddr", "==", RESOLVER), ("payload", "udp", "dport", "==", RESOLVER_PORT),
               ("counter",), ("accept",)),
              (("fib", "type", ("daddr",), "==", ("set", tuple(sorted(((x,) for x in FIB_TYPES), key=repr)))),
               ("counter",), ("drop",)),
              (("payload", "ip", "daddr", "==", "@" + SET_V4), ("counter",), ("drop",)),
              (("payload", "ip6", "daddr", "==", "@" + SET_V6), ("counter",), ("drop",))]
    return {CHAIN_OUT: [(("meta", "skuid", "==", ("set", tuple(sorted(((uid,), ("range", lo, hi)), key=repr)))), ("counter",),
                         ("jump", CHAIN_SVC)),
                        (("meta", "mark", "==", CANARY_MARK), ("counter",), ("jump", CHAIN_CANARY))],
            CHAIN_SVC: list(policy), CHAIN_CANARY: list(policy)}


def _set_elem(v):
    """One element of an anonymous set, comparable: (value,) or ("range", a, b)."""
    if isinstance(v, dict) and set(v) == {"range"} and isinstance(v["range"], list) and len(v["range"]) == 2:
        return ("range",) + tuple(_right(x) for x in v["range"])
    return (_right(v),)


def _right(v):
    if isinstance(v, dict) and set(v) == {"set"} and isinstance(v["set"], list):
        try:
            return ("set", tuple(sorted((_set_elem(x) for x in v["set"]), key=repr)))
        except TypeError:
            return ("unknown", json.dumps(v, sort_keys=True)[:200])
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
        op = "==" if op == "in" else op          # a set lookup may be listed as `in`
        if isinstance(left, dict) and isinstance(left.get("meta"), dict):
            return ("meta", left["meta"].get("key"), op, right)
        if isinstance(left, dict) and isinstance(left.get("fib"), dict):
            f = left["fib"]
            return ("fib", f.get("result"), tuple(f.get("flags") or ()), op, right)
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
    if set(chains) != {CHAIN_OUT, CHAIN_SVC, CHAIN_CANARY}:
        problems.append("chains are %s" % sorted(map(str, chains)))
    out = chains.get(CHAIN_OUT) or {}
    if (out.get("type"), out.get("hook"), out.get("policy")) != ("filter", "output", "accept"):
        problems.append("the output chain is not a filter chain on the output hook with policy accept")
    if out.get("prio") not in (0, "filter"):
        problems.append("the output chain priority is %r" % (out.get("prio"),))
    for name in (CHAIN_SVC, CHAIN_CANARY):
        c = chains.get(name) or {}
        if c.get("hook") is not None or c.get("policy") is not None:
            problems.append("the %s chain is a base chain" % name)
    want = expected_rules(uid)
    for chain in (CHAIN_OUT, CHAIN_SVC, CHAIN_CANARY):
        if rules.get(chain, []) != want[chain]:
            problems.append("the %s rules differ from the policy" % chain)
    extra = sorted(set(map(str, rules)) - {CHAIN_OUT, CHAIN_SVC, CHAIN_CANARY})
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
# A drop in the output hook is reported to a UDP sendto() as EPERM; a TCP connect() may instead retry its SYN until a
# timeout (QE re-review B-B). The behaviour proof therefore uses UDP, and every refusal must be backed by the matching
# rule's own counter in the `canary` chain: a refusal that no guard rule counted is not the guard's.
CANARY_RULES = ("accept_resolver", "drop_local", "drop_v4", "drop_v6")       # the policy chain's rules, in order
CANARY_TARGETS = (("v4", socket.AF_INET, "192.0.2.1", "drop_v4"),
                  ("mapped", socket.AF_INET6, "::ffff:192.0.2.1", "drop_v4"),
                  ("local4", socket.AF_INET, "127.0.0.1", "drop_local"),
                  ("local6", socket.AF_INET6, "::1", "drop_local"),
                  ("v6", socket.AF_INET6, "2001:db8::1", "drop_v6"))
CANARY_PAYLOAD = b"wellforge-egress-guard-canary"
TCP_CANARY_TIMEOUT_S = 1.0


def _word(e):
    if isinstance(e, PermissionError):
        return "eperm"
    if isinstance(e, socket.timeout):
        return "timeout"
    if e.errno == errno.EAFNOSUPPORT:
        return "no_ipv6"
    if e.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL):
        return "no_route"
    if e.errno == errno.ECONNREFUSED:
        return "refused"
    return errno.errorcode.get(e.errno) or "error"


def _marked(family, proto):
    s = socket.socket(family, proto)
    try:
        s.setsockopt(socket.SOL_SOCKET, SO_MARK, CANARY_MARK)
    except OSError:
        s.close()
        raise
    return s


def marked_send(family, addr, port):
    """One UDP datagram from a socket carrying CANARY_MARK (root: CAP_NET_ADMIN). `eperm`, `sent`, or a word."""
    try:
        s = _marked(family, socket.SOCK_DGRAM)
    except OSError as e:
        return _word(e)
    try:
        try:
            s.sendto(CANARY_PAYLOAD, (addr, port))
            return "sent"
        except OSError as e:
            return _word(e)
    finally:
        s.close()


def marked_connect(family, addr, port, *, timeout=TCP_CANARY_TIMEOUT_S):
    """One TCP connect() from a marked socket: `connected`, `eperm`, `timeout`, or a word. Never raises."""
    try:
        s = _marked(family, socket.SOCK_STREAM)
    except OSError as e:
        return _word(e)
    try:
        s.settimeout(timeout)
        try:
            s.connect((addr, port))
            return "connected"
        except OSError as e:
            return _word(e)
    finally:
        s.close()


def chain_counters(listing, chain):
    """{rule name: packets} of a policy chain in an `nft -j list table` listing (CANARY_RULES order), or None."""
    try:
        rules = [r["rule"] for r in listing["nftables"] if isinstance(r, dict) and "rule" in r and r["rule"].get("chain") == chain]
        out = {}
        for name, rule in zip(CANARY_RULES, rules):
            pk = [x["counter"]["packets"] for x in rule.get("expr", []) if isinstance(x, dict) and "counter" in x]
            if len(pk) != 1 or not isinstance(pk[0], int) or isinstance(pk[0], bool):
                return None
            out[name] = pk[0]
        return out if len(out) == len(CANARY_RULES) and len(rules) == len(CANARY_RULES) else None
    except (KeyError, TypeError, AttributeError):
        return None


def judge_canary(results, before, after):
    """results: {name: word}; before/after: the `canary` chain's counters around the probes.

    v4 and local4 must be refused (EPERM); the IPv6-socket ones refused, or no IPv6 path at all (`no_ipv6`; `v6` also
    `no_route`): nothing can leave either way. The resolver control over UDP must be answered; over TCP it must not
    connect. Every refusal must be counted by its own rule (and the answered query by the resolver accept)."""
    problems = []
    if before is None or after is None:
        return ["the canary chain's counters could not be read"]
    need = dict.fromkeys(CANARY_RULES, 0)
    for name, _fam, _addr, rule in CANARY_TARGETS:
        got = results.get(name)
        ok = ("eperm",) if name in ("v4", "local4") else ("eperm", "no_ipv6", "no_route") if name == "v6" else ("eperm", "no_ipv6")
        if got not in ok:
            problems.append("canary %s: %s (enforcement must refuse it locally: %s)" % (name, got, "/".join(ok)))
        if got == "eperm":
            need[rule] += 1
    if results.get("resolver") != "answered":
        problems.append("resolver control: %s (a DNS query over UDP must pass the exception)" % results.get("resolver"))
    else:
        need["accept_resolver"] += 1
    if results.get("resolver_tcp") not in ("eperm", "timeout"):
        problems.append("resolver TCP control: %s (TCP to the resolver is not excepted: it must not connect)"
                        % results.get("resolver_tcp"))
    else:
        need["drop_local"] += 1
    for rule in CANARY_RULES:
        got = after.get(rule, 0) - before.get(rule, 0)
        if got < need[rule]:
            problems.append("canary chain rule %s counted %d packet(s), at least %d expected: the refusals are not the "
                            "guard's" % (rule, got, need[rule]))
    return problems


# a DNS query for `localhost` A (systemd-resolved answers it itself: no upstream, no name of this node leaves)
DNS_QUERY = (b"\x57\x46\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + b"\x09localhost\x00" + b"\x00\x01\x00\x01")


def marked_dns(addr, port, *, timeout=CANARY_TIMEOUT_S):
    """One marked UDP DNS query: `answered` (a reply with our id), else a word. Never raises."""
    try:
        s = _marked(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError as e:
        return _word(e)
    try:
        s.settimeout(timeout)
        try:
            s.sendto(DNS_QUERY, (addr, port))
            data = s.recv(4096)
        except OSError as e:
            return _word(e)
        return "answered" if data[:2] == DNS_QUERY[:2] and len(data) >= 12 and data[2] & 0x80 else "malformed"
    finally:
        s.close()


def run_canary(send=marked_send, dns=marked_dns, connect=marked_connect):
    out = {name: send(fam, addr, CANARY_PORT) for name, fam, addr, _rule in CANARY_TARGETS}
    out["resolver"] = dns(RESOLVER, RESOLVER_PORT)
    out["resolver_tcp"] = connect(socket.AF_INET, RESOLVER, RESOLVER_PORT)
    return out


# ── 2b. the real dispatch: sockets of the service uid and of its subordinate range (security re-review M2) ─────────
UID_PROBE_TARGET = ("192.0.2.1", CANARY_PORT)


def uid_probe_uids(uid):
    lo, hi = ID.subid_range(uid)
    return (uid, lo, hi)


def probe_as(uid, *, timeout=CANARY_TIMEOUT_S):
    """Fork, drop to `uid` (no groups, nogroup gid), send one unmarked UDP datagram to a documentation address: the
    child's exit code says `eperm` (0), `sent` (2) or another error (3). Root only. Never raises."""
    try:
        pid = os.fork()
    except OSError as e:
        return "fork_" + (errno.errorcode.get(e.errno) or "error")
    if pid == 0:                                 # pragma: no cover - the child
        code = 3
        try:
            os.setgroups([])
            os.setresgid(65534, 65534, 65534)
            os.setresuid(uid, uid, uid)
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.sendto(CANARY_PAYLOAD, UID_PROBE_TARGET)
                code = 2
            except PermissionError:
                code = 0
        except BaseException:                    # noqa: BLE001
            code = 3
        os._exit(code)
    deadline = time.monotonic() + timeout
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            code = os.waitstatus_to_exitcode(status)
            return {0: "eperm", 2: "sent"}.get(code, "error")
        if time.monotonic() > deadline:
            try:
                os.kill(pid, 9)                  # our own child, by its exact pid
                os.waitpid(pid, 0)
            except OSError:
                pass
            return "timeout"
        time.sleep(0.01)


def judge_uid_probe(results, before, after):
    """results: {uid: word}; before/after: the `service_identity` chain's counters. Every probed uid must be refused and
    the service chain's v4 drop must have counted at least that many packets."""
    if results is None:
        return []
    problems = ["uid probe %s: %s (a socket of this uid must be refused by the guard)" % (u, w)
                for u, w in sorted(results.items()) if w != "eperm"]
    if before is None or after is None:
        problems.append("the service chain's counters could not be read")
    elif after.get("drop_v4", 0) - before.get("drop_v4", 0) < len(results):
        problems.append("the service chain's v4 drop counted %d packet(s), at least %d expected"
                        % (after.get("drop_v4", 0) - before.get("drop_v4", 0), len(results)))
    return problems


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


RESOLVECTL = "/usr/bin/resolvectl"
RESOLVED_DROPIN = "/etc/systemd/resolved.conf.d/90-wellforge-egress-guard.conf"
RESOLVED_DROPIN_TEXT = ("# Managed by forge-node (WF-008C egress guard): the stub resolves names over unicast DNS only.\n"
                        "[Resolve]\nLLMNR=no\nMulticastDNS=no\n")


def judge_protocols(text):
    """`resolvectl status`: every `Protocols:` line (global and per link) must show LLMNR and mDNS off. LLMNR and mDNS are
    sent by systemd-resolved itself, under its own uid, to the local link: the guard cannot see them (security re-review
    L1). No Protocols line at all is not a verification."""
    lines = [ln.split(":", 1)[1].split() for ln in text.splitlines() if ln.strip().startswith("Protocols:")]
    if not lines:
        return ["resolvectl status shows no Protocols line"]
    bad = sorted({w for words in lines for w in words if w in ("+LLMNR", "+mDNS")})
    return ["systemd-resolved has %s enabled: names would be resolved over multicast on the local link" % w for w in bad]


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
def status_record(uid, now, canary, upstream, uid_probe=None):
    """The status the node reads (world-readable): no addresses beyond the policy's own (security re-review L5)."""
    return {"schema": STATUS_SCHEMA, "result": "enforced", "uid": uid, "policy_digest": policy_digest(uid),
            "resolver": RESOLVER, "verified_at": now, "canary": canary, "resolver_upstream_count": len(upstream or ()),
            "uid_probe": uid_probe}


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


def marker_path():
    return os.path.join(MARKER_DIR, MARKER_NAME)


def marker_present(path=None, lstat=os.lstat):
    """True while the fail-closed marker exists. Fail-safe: anything but a plain 'no such file' (a link, an unreadable
    directory) counts as present."""
    try:
        lstat(path or marker_path())
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def read_status(now, uid, *, path=None, reader=None, marker=None):
    """For the node service (no privilege): None, or the reason the guard is not proven. The fail-closed marker is read
    first: while it exists the guard is not proven, whatever a status file says."""
    from . import config as CF
    if (marker or marker_present)():
        return "failed_closed"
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
    sleep = staticmethod(time.sleep)

    @staticmethod
    def run(argv, data=None):
        try:
            p = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False)
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"
        except OSError as e:                      # nft or systemctl missing: a failure, never an exception (review M3)
            return 127, "", errno.errorcode.get(e.errno) or "error"
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")[-2000:]

    @staticmethod
    def read(path):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(1 << 20)

    send = staticmethod(marked_send)
    connect = staticmethod(marked_connect)
    dns = staticmethod(marked_dns)
    probe_as = staticmethod(probe_as)

    @staticmethod
    def unit_state(unit):
        """systemctl is-active's word ("active", "inactive", "failed", ...), or "" when it gave none."""
        return RealHost.run([SYSTEMCTL, "is-active", unit])[1].strip()

    @staticmethod
    def ensure_resolved_dropin(path=None, run=None):
        """True when the drop-in had to be (re)written, or resolved still reported LLMNR/mDNS on, and systemd-resolved was
        restarted. Read and written without following links; the new file is created exclusively, chmod-ed and fsynced
        through its descriptor, renamed, and the directory fsynced (re-review L4). An unreadable or undecodable file is
        rewritten (re-check LOW-2). `path`/`run`: tests only."""
        path, run = path or RESOLVED_DROPIN, run or RealHost.run
        same = False
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "r", encoding="utf-8") as f:
                same = f.read(4096) == RESOLVED_DROPIN_TEXT
        except (OSError, ValueError):
            pass
        if same:
            rc, out, _e = run([RESOLVECTL, "status", "--no-pager"])
            if rc == 0 and not judge_protocols(out):
                return False
        else:
            parent = os.path.dirname(path)
            os.makedirs(parent, mode=0o755, exist_ok=True)
            tmp = path + ".tmp"
            if os.path.lexists(tmp):
                os.unlink(tmp)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(f.fileno(), 0o644)      # the umask may have narrowed the create mode
                f.write(RESOLVED_DROPIN_TEXT)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            dfd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        run([SYSTEMCTL, "restart", "systemd-resolved.service"])
        return True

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
    def user_name(uid):
        import pwd
        try:
            return pwd.getpwuid(uid).pw_name
        except KeyError:
            return None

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

    marker_present = staticmethod(lambda: marker_present())

    @staticmethod
    def identity_processes(uid):
        """How many live processes carry the service uid or one of its subordinate uids (real, effective, saved or fs)."""
        lo, hi = ID.subid_range(uid)
        n = 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/status" % pid, encoding="utf-8") as f:
                    line = next((ln for ln in f if ln.startswith("Uid:")), "")
            except OSError:
                continue
            ids = [int(x) for x in line.split()[1:] if x.isdigit()]
            if any(i == uid or lo <= i <= hi for i in ids):
                n += 1
        return n

    @staticmethod
    def _marker_dir():
        if not os.path.lexists(MARKER_DIR):
            os.makedirs(MARKER_DIR, mode=0o755, exist_ok=True)
            os.chmod(MARKER_DIR, 0o755)          # the umask may have narrowed it: the node must be able to look (review L6)
        st = os.lstat(MARKER_DIR)
        if (not os.path.isdir(MARKER_DIR) or os.path.islink(MARKER_DIR) or st.st_uid != 0 or st.st_mode & 0o022
                or st.st_mode & 0o005 != 0o005):
            raise NodeError("install_unsafe", "the guard marker directory is not a root-owned 0755 directory",
                            "inspect %s" % MARKER_DIR)
        return MARKER_DIR

    @staticmethod
    def _fsync_dir(d):
        dfd = os.open(d, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    @staticmethod
    def write_marker(rec):
        """Durably (file and directory fsynced) before the caller stops anything."""
        d = RealHost._marker_dir()
        tmp = os.path.join(d, ".%s.%d" % (MARKER_NAME, os.getpid()))
        if os.path.lexists(tmp):
            os.unlink(tmp)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, (json.dumps(rec, sort_keys=True) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, os.path.join(d, MARKER_NAME))
        RealHost._fsync_dir(d)

    @staticmethod
    def clear_marker():
        d = RealHost._marker_dir()
        try:
            os.unlink(os.path.join(d, MARKER_NAME))
        except FileNotFoundError:
            pass
        RealHost._fsync_dir(d)


def _listing(host):
    rc, out, _err = host.run([NFT, "-j", "list", "table", FAMILY, TABLE])
    if rc != 0:
        return None, "the guard table is absent (nft rc %d)" % rc
    try:
        return json.loads(out), None
    except ValueError:
        return None, "nft listing is not JSON"


def verify(host, uid, *, probe_uids=False, strict_reload=False):
    """[] when the guard is enforced and every precondition holds; also returns the evidence (canary, upstream, uid probe).
    probe_uids: also send as the service uid and both ends of its subordinate range (apply only, with the node stopped:
    a process of the service identity beside a running node would trip its runtime-identity guard, A20)."""
    problems, evidence = [], {}
    before, err = _listing(host)
    if err:
        problems.append(err)
    else:
        problems += judge_structure(before, uid)
    evidence["canary"] = run_canary(host.send, host.dns, host.connect)
    after, err2 = _listing(host)
    problems += judge_canary(evidence["canary"], chain_counters(before, CHAIN_CANARY) if before else None,
                             chain_counters(after, CHAIN_CANARY) if after else None)
    evidence["uid_probe"] = None
    if probe_uids:
        # Probe only when systemd plainly says the node AND the user manager are down (fail-safe: any other word, or no
        # word, skips, since a probe beside a live node or container would trip A20; security re-review L1).
        if not all(host.unit_state(u) in ("inactive", "failed") for u in (NODE_UNIT, "user@%d.service" % uid)):
            evidence["uid_probe"] = {"skipped": "node_active"}
        else:
            s_before = chain_counters(after, CHAIN_SVC) if after else None
            res = {str(u): host.probe_as(u) for u in uid_probe_uids(uid)}
            done, _ = _listing(host)
            problems += judge_uid_probe(res, s_before, chain_counters(done, CHAIN_SVC) if done else None)
            evidence["uid_probe"] = res
    try:
        ns = nameservers(host.read("/etc/resolv.conf"))
        udp = host.socket_owners(listener_inodes(host.read("/proc/net/udp"), tcp=False))
        tcp = host.socket_owners(listener_inodes(host.read("/proc/net/tcp"), tcp=True))
        problems += judge_resolver(ns, udp, tcp, host.user_uid(RESOLVER_USER))
    except OSError as e:
        problems.append("the resolver could not be verified (%s)" % (errno.errorcode.get(e.errno) or "error"))
    hard, pending = split_pending_reload(_wiring(host, uid))
    problems += hard + (pending if strict_reload else [])  # strict at apply; a tick only observes it
    evidence["pending_reload"] = [] if strict_reload else pending
    rc, out, _e = host.run([RESOLVECTL, "status", "--no-pager"])
    problems += judge_protocols(out) if rc == 0 else ["resolvectl status failed (rc %d)" % rc]
    try:
        evidence["resolver_upstream"] = [a for a in nameservers(host.read("/run/systemd/resolve/resolv.conf"))
                                         if _is_ip(a)]
    except OSError:
        evidence["resolver_upstream"] = None
    if not evidence["resolver_upstream"]:       # the stub must forward somewhere known (security review L5)
        problems.append("the resolver's upstream servers could not be read")
    try:
        problems += judge_subids(subid_ranges(host.read("/etc/subuid"), host.user_name(uid), uid), uid)
    except FileNotFoundError:
        pass                                     # no subordinate ids at all: nothing outside the guarded range
    except OSError:
        problems.append("/etc/subuid could not be read")
    try:
        problems += judge_gateways(default_gateways(host.read("/proc/net/route"), _maybe(host, "/proc/net/ipv6_route")))
    except (OSError, ValueError):
        problems.append("the default gateways could not be read")
    return problems, evidence


PENDING_RELOAD = "needs a daemon-reload"


def split_pending_reload(problems):
    """(hard, pending): a pending daemon-reload is judged strictly at apply (every boot, where the loaded configuration is
    the one on disk) and only observed on the timer's ticks: an upgrade rewriting the unit files, or a distro update of
    the user@ template, must not fail a healthy node closed between the write and its reload (security re-check NEW-1)."""
    return ([p for p in problems if PENDING_RELOAD not in p], [p for p in problems if PENDING_RELOAD in p])


def judge_wiring(w, uid):
    """The guard's boot wiring (security re-review M1 and re-check MEDIUM-1), from `systemctl` answers `w`:
    - `enabled`: is-enabled of the guard, exactly "enabled" (a runtime-only link does not survive a reboot);
    - `user_requires` / `node_requires`: the loaded Requires of user@<uid> and of the node, each naming the guard (the
      node's also naming user@<uid>: a failed user manager never leaves the node running without a runtime, §7.64);
    - `rtdir_partof`: the loaded PartOf of user-runtime-dir@<uid>, naming the guard (its restart recreates the runtime
      directory, §7.64);
    - `guard_before`: the guard's Before, naming user@<uid> and the node; `node_after`: the node's After, naming the guard
      (Requires alone starts them in parallel);
    - `reload`: NeedDaemonReload of the guard, user@<uid> and the node, each exactly "no" (the loaded configuration is the
      one on disk, so the next boot sees the same wiring).
    A value of None means systemctl gave no answer."""
    um = "user@%d.service" % uid
    rd = runtime_dir_unit(uid)
    out = []
    if w.get("enabled") != "enabled":
        out.append("the guard unit is not enabled (is-enabled: %s)" % (w.get("enabled") or "no answer"))
    for key, unit, need in (("user_requires", um, (GUARD_UNIT,)), ("node_requires", NODE_UNIT, (GUARD_UNIT, um)),
                            ("guard_before", GUARD_UNIT, (um, NODE_UNIT)), ("node_after", NODE_UNIT, (GUARD_UNIT, um)),
                            ("rtdir_partof", rd, (GUARD_UNIT,))):
        val = w.get(key)
        prop = {"rtdir_partof": "PartOf"}.get(key) or key.split("_")[1].capitalize()
        if val is None:
            out.append("%s %s could not be read" % (unit, prop))
            continue
        for n in need:
            if n not in val.split():
                out.append("%s %s does not name %s" % (unit, prop, n))
    for unit, val in sorted((w.get("reload") or {}).items()):
        if not val:
            out.append("%s NeedDaemonReload could not be read" % unit)
        elif val != "no":
            out.append("%s %s (NeedDaemonReload: %s): the loaded wiring may not be the one on disk"
                       % (unit, PENDING_RELOAD, val))
    if set((w.get("reload") or {})) != {GUARD_UNIT, um, NODE_UNIT, rd}:
        out.append("NeedDaemonReload was not read for every unit")
    return out


def _show(host, prop, unit):
    rc, out, _e = host.run([SYSTEMCTL, "show", "-p", prop, "--value", unit])
    return out.strip() if rc == 0 else None


def _wiring(host, uid):
    um = "user@%d.service" % uid
    _rc, out, _e = host.run([SYSTEMCTL, "is-enabled", GUARD_UNIT])
    return judge_wiring({
        "enabled": out.strip(),
        "user_requires": _show(host, "Requires", um), "node_requires": _show(host, "Requires", NODE_UNIT),
        "guard_before": _show(host, "Before", GUARD_UNIT), "node_after": _show(host, "After", NODE_UNIT),
        "rtdir_partof": _show(host, "PartOf", runtime_dir_unit(uid)),
        "reload": {u: _show(host, "NeedDaemonReload", u) for u in (GUARD_UNIT, um, NODE_UNIT, runtime_dir_unit(uid))}}, uid)


def subid_ranges(text, name, uid):
    """[(start, count)] of the account's lines in /etc/subuid (by name or uid; runtimeid.read_subids' matching)."""
    out = []
    for line in text.splitlines():
        parts = line.strip().split(":")
        if len(parts) == 3 and parts[0] in (name, str(uid)) and parts[1].isdigit() and parts[2].isdigit():
            out.append((int(parts[1]), int(parts[2])))
    return out


def judge_subids(ranges, uid):
    """The guard jumps for the uid and the installer's subordinate range only: any other subordinate range of the account
    would let a socket owned by one of its ids skip the guard (security review M1)."""
    lo, hi = ID.subid_range(uid)
    return ["subordinate uid range %d:%d is outside the guarded range %d-%d" % (a, n, lo, hi)
            for a, n in ranges if not (n >= 1 and lo <= a and a + n - 1 <= hi)]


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


CHECK_RETRY_S = 0.5


def _safe_log(log):
    """A logger that never raises (re-check LOW-1): a failing journal write must not skip a stop."""
    if log is None:
        return lambda *_a: None

    def safe(*a):
        try:
            log(*a)
        except Exception:                        # noqa: BLE001
            pass
    return safe


def stop_argv(uid):
    """ONE systemctl call, irreversible jobs. The guard is last: its stop also stops this check (Requisite=), which kills
    this process, so every other job is queued before it. Stopping the timer means no further check start is queued; the
    guard's stop alone would also stop the node and the user manager (they require it), the explicit jobs do not rely on it."""
    return [SYSTEMCTL, "stop", "--no-block", STOP_JOB_MODE, CHECK_TIMER, NODE_UNIT, "user@%d.service" % uid, GUARD_UNIT]


def fail_closed(host, uid, log=None, reason="verification_failed"):
    """Durable fail-closed (§7.60), each step on its own (one failing never skips the next):
    1. the marker, written and fsynced BEFORE any stop (kept, not rewritten, when already there);
    2. the ruleset re-loaded (a deleted or edited table is enforced again at once, security re-review L2);
    3. the status removed;
    4. the stops, one irreversible transaction request (stop_argv); a refused request is logged and retried unit by unit.
    While the marker exists nothing re-arms the guard: an interrupted stop is re-issued by the next check, and a boot
    refuses at apply."""
    log = _safe_log(log)
    try:
        if not host.marker_present():
            host.write_marker({"schema": MARKER_SCHEMA, "uid": uid, "reason": reason, "failed_at": host.wall()})
            log("egress_guard", "refused", "fail_closed: marker %s written (%s)" % (marker_path(), reason))
    except Exception as e:                       # noqa: BLE001 - the stops still run
        log("egress_guard", "refused", "fail_closed: the marker could not be written (%s)" % type(e).__name__)
    try:
        rc = host.run([NFT, "-f", "-"], ruleset(uid).encode("utf-8"))[0]
    except Exception:                            # noqa: BLE001
        rc = 1
    if rc != 0:
        log("egress_guard", "refused", "fail_closed: the ruleset could not be re-loaded (rc %d)" % rc)
    try:
        host.remove_status()
    except Exception as e:                       # noqa: BLE001
        log("egress_guard", "refused", "fail_closed: the status could not be removed (%s)" % type(e).__name__)
    try:
        rc = host.run(stop_argv(uid))[0]
    except Exception:                            # noqa: BLE001
        rc = 1
    if rc == 0:
        return
    log("egress_guard", "refused", "fail_closed: the stop request failed (rc %d); stopping unit by unit" % rc)
    for unit in stop_argv(uid)[4:]:
        try:
            rc = host.run([SYSTEMCTL, "stop", "--no-block", STOP_JOB_MODE, unit])[0]
        except Exception:                        # noqa: BLE001
            rc = 1
        if rc != 0:
            log("egress_guard", "refused", "fail_closed: systemctl stop %s rc %d" % (unit, rc))


def _has_marker(host):
    try:
        return host.marker_present()
    except Exception:                            # noqa: BLE001 - unknown is present (fail-safe)
        return True


def apply(host, uid, log):
    log = _safe_log(log)
    if _has_marker(host):                            # a boot or a restart never re-arms a failed-closed guard (§7.60)
        try:
            host.run([NFT, "-f", "-"], ruleset(uid).encode("utf-8"))   # still enforced, though nothing should run
        except Exception:                        # noqa: BLE001
            pass
        host.remove_status()
        log("egress_guard", "refused", "failed_closed: marker %s present; run as root: forge-node egress-guard recover"
            % marker_path())
        return False
    try:
        if host.ensure_resolved_dropin():
            log("egress_guard", "ok", "systemd-resolved: LLMNR and mDNS turned off (%s)" % RESOLVED_DROPIN)
    except OSError as e:
        log("egress_guard", "refused", "the resolved drop-in could not be written (%s)" % (errno.errorcode.get(e.errno) or "error"))
        host.remove_status()
        return False
    try:
        rc, _out, err = host.run([NFT, "-f", "-"], ruleset(uid).encode("utf-8"))
    except Exception as e:                       # noqa: BLE001 - any failure to load is a refusal (review M3)
        rc, err = 1, type(e).__name__
    if rc != 0:
        log("egress_guard", "refused", "nft_load_failed rc=%d" % rc)
        host.remove_status()
        return False
    # at boot systemd-resolved may still be starting: retry the verification for a bounded time before failing (QE S1)
    for _ in range(APPLY_ATTEMPTS - 1):
        try:
            if not verify(host, uid)[0]:
                break
        except Exception:                        # noqa: BLE001 - the final check below decides and logs
            pass
        host.sleep(APPLY_RETRY_S)
    return check(host, uid, log, stop_on_failure=False, probe_uids=True, strict_reload=True)


def _verify(host, uid, probe_uids, strict_reload=False):
    try:
        return verify(host, uid, probe_uids=probe_uids, strict_reload=strict_reload)
    except Exception as e:                       # noqa: BLE001 - an unexpected error is not a verification (review M3)
        return ["the verification raised %s" % type(e).__name__], {}


def check(host, uid, log, *, stop_on_failure=True, probe_uids=False, strict_reload=False):
    log = _safe_log(log)
    if _has_marker(host):                            # never re-armed by a check: the stops are re-issued instead (§7.60)
        log("egress_guard", "refused", "failed_closed: marker %s present; run as root: forge-node egress-guard recover"
            % marker_path())
        if stop_on_failure:
            fail_closed(host, uid, log, "marker_present")
        else:
            host.remove_status()
        return False
    problems, evidence = _verify(host, uid, probe_uids, strict_reload)
    if problems:                                 # one re-check before failing: a passing hiccup is not a loss (QE re-review)
        host.sleep(CHECK_RETRY_S)
        problems, evidence = _verify(host, uid, probe_uids, strict_reload)
    if problems:
        for p in problems[:20]:
            log("egress_guard", "refused", p)
        if stop_on_failure:
            fail_closed(host, uid, log, "verification_failed")
        else:
            host.remove_status()
        return False
    try:
        host.write_status(status_record(uid, host.wall(), evidence["canary"], evidence.get("resolver_upstream"),
                                        evidence.get("uid_probe")))
    except (NodeError, OSError):              # the guard unit's RuntimeDirectory is gone (the guard was stopped) or unsafe
        log("egress_guard", "refused", "status_unwritable")
        if stop_on_failure:
            fail_closed(host, uid, log, "status_unwritable")
        return False
    if _has_marker(host):                            # a marker written meanwhile (another check): the status must not stand
        host.remove_status()
        return False
    if evidence.get("uid_probe") is not None:      # durable evidence: the status is rewritten by every timer check
        log("egress_guard", "ok", "uid_probe %s" % json.dumps(evidence["uid_probe"], sort_keys=True))
    for p in evidence.get("pending_reload") or []:
        log("egress_guard", "observed", p)
    log("egress_guard", "ok", "enforced policy %s" % policy_digest(uid)[:16])
    return True


QUIET = ("inactive", "failed")


def recover(host, uid, log):
    """`forge-node egress-guard recover` (root): the only way out of a durable fail-closed (§7.60). It refuses while the
    check, its timer, the node or the user manager is live, or while any process of the service identity (its uid or a
    subordinate uid) remains. Then the ruleset is re-loaded and fully verified (structure, canary, uid probe, resolver,
    wiring, strictly); only then is the marker cleared and the guard restarted (its apply verifies again and writes the
    status), then the timer and the node are started. Any failure before the clear leaves the marker; a failed restart
    writes it again, so a second `recover` does the whole verification again. Without a marker it succeeds only on a
    running guard and node (nothing to recover)."""
    log = _safe_log(log)
    um = "user@%d.service" % uid
    if not _has_marker(host):
        live = {u: host.unit_state(u) for u in (GUARD_UNIT, CHECK_TIMER, NODE_UNIT)}
        if all(v == "active" for v in live.values()):
            log("egress_guard", "ok", "recover: no failed-closed marker and the guard, timer and node are running")
            return True
        log("egress_guard", "refused", "recover: no failed-closed marker, but not running (%s): start the guard with "
            "systemctl start %s" % (", ".join("%s %s" % (u, v or "unknown") for u, v in sorted(live.items())), GUARD_UNIT))
        return False
    states = {u: host.unit_state(u) for u in (NODE_UNIT, um, CHECK_UNIT, CHECK_TIMER)}
    if not all(v in QUIET for v in states.values()):
        log("egress_guard", "refused", "recover: the node, the user manager, the check and its timer must be stopped "
            "first (%s)" % ", ".join("%s %s" % (u, v or "unknown") for u, v in sorted(states.items())))
        return False
    try:
        n = host.identity_processes(uid)
    except Exception:                            # noqa: BLE001 - unknown is not quiet
        n = None
    if n != 0:
        log("egress_guard", "refused", "recover: %s process(es) of the service identity still run"
            % ("an unknown number of" if n is None else n))
        return False
    try:
        rc = host.run([NFT, "-f", "-"], ruleset(uid).encode("utf-8"))[0]
    except Exception:                            # noqa: BLE001
        rc = 1
    if rc != 0:
        log("egress_guard", "refused", "recover: the ruleset could not be loaded (rc %d)" % rc)
        return False
    problems, evidence = _verify(host, uid, True, True)
    probe = evidence.get("uid_probe") or {}
    if not problems and (not isinstance(probe, dict) or "skipped" in probe or str(uid) not in probe):
        problems = ["the service identity was not probed"]
    if problems:
        for p in problems[:20]:
            log("egress_guard", "refused", "recover: %s" % p)
        return False
    try:
        host.clear_marker()
    except Exception as e:                       # noqa: BLE001
        log("egress_guard", "refused", "recover: the marker could not be cleared (%s)" % type(e).__name__)
        return False
    log("egress_guard", "ok", "recover: enforcement verified (policy %s); marker cleared" % policy_digest(uid)[:16])
    rc = host.run([SYSTEMCTL, "restart", GUARD_UNIT])[0]
    if rc != 0:
        log("egress_guard", "refused", "recover: the guard did not start (rc %d); the marker is written again" % rc)
        try:
            host.write_marker({"schema": MARKER_SCHEMA, "uid": uid, "reason": "recover_failed", "failed_at": host.wall()})
        except Exception as e:                   # noqa: BLE001 - the guard is not active: nothing that requires it runs
            log("egress_guard", "refused", "recover: the marker could not be written again (%s)" % type(e).__name__)
        return False
    rc = host.run([SYSTEMCTL, "start", CHECK_TIMER, NODE_UNIT])[0]
    if rc != 0:
        log("egress_guard", "refused", "recover: the timer or the node did not start (rc %d)" % rc)
        return False
    log("egress_guard", "ok", "recover: guard, timer and node started")
    return True
