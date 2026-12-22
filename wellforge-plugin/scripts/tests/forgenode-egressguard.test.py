"""forgenode.egressguard, the guest-local egress guard (WF-008C 5.2b remediation; decisions.md D1 amendment 2026-12-22).

Deterministic (any OS, no privilege, nothing on the host touched):
1. the policy: the relay's own forbidden ranges (one source), the hypervisor gateways, private networks, metadata endpoints
   and IPv4-mapped IPv6 covered, global destinations NOT blocked; one exact resolver exception; deterministic ruleset/digest.
2. the structure judge against `nft -j` listings: exact passes; every weakening (a missing jump, another uid, a reordered or
   added accept, a wider resolver exception, a removed or added set element, another chain, set, hook or policy) fails.
3. the behavioural canary: documentation addresses only (never the host side); EPERM required, a connected or timed-out
   probe fails; the resolver control must connect.
4. the resolver identity (resolv.conf exactly the stub, both listeners systemd-resolved's) and the default gateways.
5. the status the node service reads: fresh, this uid, this policy digest, root-owned; every other state refuses.
6. apply/check through a fake host: success writes the status; any failure removes it and stops the guard, the user
   manager and the node (fail closed); an nft load failure writes nothing.
Real (Linux, root, `nft` present and WF_EGRESS_GUARD_REAL=1, as on the CI runner): the rendered ruleset loads, the REAL
`nft -j` listing passes the structure judge, the canary is refused locally, a process of a test uid gets EPERM towards
192.0.2.1 and 127.0.0.1, and the table is removed again.
Run: python3 wellforge-plugin/scripts/tests/forgenode-egressguard.test.py
"""
import copy
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import egressguard as EG  # noqa: E402
from forgenode import identity as ID  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402
from forgeworker.backends import egress_relay as ER  # noqa: E402

C = T.Checker("forgenode-egressguard")
UID = 401

# ── 1. the policy ────────────────────────────────────────────────────────────────────────────────────────────────
print("# 1. policy")
v4, v6 = EG.forbidden()
C.check("the v4 set is the relay's FORBIDDEN_V4, collapsed (one source of truth)", v4,
        sorted(ipaddress.collapse_addresses(ER.FORBIDDEN_V4), key=lambda n: (int(n.network_address), n.prefixlen)))
C.check("the v6 set is the relay's FORBIDDEN_V6, collapsed", v6,
        sorted(ipaddress.collapse_addresses(ER.FORBIDDEN_V6), key=lambda n: (int(n.network_address), n.prefixlen)))
C.true("no element overlaps another (nft interval sets refuse overlaps)",
       all(not a.overlaps(b) for i, a in enumerate(v4 + v6) for b in (v4 + v6)[i + 1:] if a.version == b.version))


def blocked(addr):
    a = ipaddress.ip_address(addr)
    return any(a in n for n in (v4 if a.version == 4 else v6))


for addr, why in (("192.168.5.2", "the Lima host gateway (5.2b)"), ("192.168.5.3", "Lima's host resolver"),
                  ("10.0.2.2", "slirp's host loopback alias"), ("10.0.2.3", "slirp's DNS address"),
                  ("169.254.169.254", "the v4 metadata endpoint"), ("fd00:ec2::254", "the v6 metadata endpoint"),
                  ("127.0.0.1", "the node's loopback"), ("::1", "the node's v6 loopback"),
                  ("100.100.100.100", "CGNAT (a tailnet resolver)"), ("172.17.0.1", "a Docker bridge"),
                  ("10.1.2.3", "a private network"), ("fe80::1", "v6 link-local"), ("fc00::1", "v6 ULA"),
                  ("::ffff:192.168.5.2", "the host gateway, IPv4-mapped"), ("::ffff:1.1.1.1", "any IPv4-mapped address"),
                  ("192.0.2.1", "the v4 canary"), ("2001:db8::1", "the v6 canary")):
    C.true("blocked: %s (%s)" % (addr, why), blocked(addr))
for addr in ("1.1.1.1", "8.8.8.8", "140.82.112.3", "2606:4700:4700::1111", "2001:4860:4860::8888"):
    C.true("NOT blocked: the global destination %s (the relay's spliced connections still work)" % addr, not blocked(addr))
C.true("the resolver exception sits inside a blocked range (127/8): only its exact accept rules let it through",
       blocked(EG.RESOLVER))

rs = EG.ruleset(UID)
C.check("the ruleset is deterministic", EG.ruleset(UID), rs)
C.true("the ruleset replaces the table atomically (table, delete table, definition in one script)",
       rs.startswith("table inet wellforge_egress_guard\ndelete table inet wellforge_egress_guard\ntable inet "))
SLO, SHI = ID.subid_range(UID)
C.true("the ruleset jumps for the service uid AND its whole subordinate range (security review M1), the mark to canary",
       "meta skuid { 401, %d-%d } counter jump service_identity" % (SLO, SHI) in rs
       and "meta mark 0x57464701 counter jump canary" in rs and rs.count("jump") == 2)
C.check("the subordinate range is the installer's own (identity.user_commands)",
        [c for c in __import__("forgenode.identity", fromlist=["x"]).user_commands("linux", "wellforge", UID, UID, "/h")
         if "--add-subuids" in c][0][2], "%d-%d" % (SLO, SHI))
svc = rs[rs.index("chain service_identity {"):rs.index("chain canary {")]
can = rs[rs.index("chain canary {"):]
C.check("the canary chain is an exact copy of service_identity's rules (its own counters, QE B1)",
        svc.split("{", 1)[1].strip(), can.split("{", 1)[1].rstrip().rstrip("}").strip())
C.true("the resolver exception is exactly 127.0.0.53 UDP 53, then the node's own addresses, then the sets are dropped",
       svc.index("ip daddr 127.0.0.53 udp dport 53 counter accept") < svc.index("fib daddr type { anycast, broadcast, local, multicast } counter drop")
       < svc.index("ip daddr @forbidden_v4 counter drop") < svc.index("ip6 daddr @forbidden_v6 counter drop")
       and svc.count(" accept\n") == 1)
C.true("TCP to the resolver is NOT excepted (not needed: it stays dropped by 127/8)", "tcp dport" not in rs)
C.check("the digest is the ruleset's sha256", EG.policy_digest(UID), __import__("hashlib").sha256(rs.encode()).hexdigest())
C.true("another uid is another policy", EG.policy_digest(UID + 1) != EG.policy_digest(UID))
for bad in (0, -1, True, "401", None, 299, 64123):
    C.raises("no ruleset for uid %r" % (bad,), "config_invalid", lambda b=bad: EG.ruleset(b))
C.true("canary targets are documentation addresses only: no probe ever targets the host side",
       all(ipaddress.ip_address(a) in ipaddress.ip_network("192.0.2.0/24") or
           ipaddress.ip_address(a) in ipaddress.ip_network("2001:db8::/32") or a == "::ffff:192.0.2.1"
           for _n, _f, a in EG.CANARY_TARGETS))


# ── 2. structure ─────────────────────────────────────────────────────────────────────────────────────────────────
print("# 2. structure")


def _elem(n):
    return str(n.network_address) if n.prefixlen == n.max_prefixlen else {"prefix": {"addr": str(n.network_address),
                                                                                       "len": n.prefixlen}}


def _m(left, right):
    return {"match": {"op": "==", "left": left, "right": right}}


def _p(proto, field):
    return {"payload": {"protocol": proto, "field": field}}


CNT = {"counter": {"packets": 3, "bytes": 180}}


def _policy(t, chain, h):
    return [{"rule": dict(t, chain=chain, handle=h, expr=[_m(_p("ip", "daddr"), "127.0.0.53"), _m(_p("udp", "dport"), 53),
                                                          CNT, {"accept": None}])},
            {"rule": dict(t, chain=chain, handle=h + 1, expr=[_m({"fib": {"result": "type", "flags": ["daddr"]}},
                                                                 {"set": ["local", "broadcast", "anycast", "multicast"]}),
                                                              CNT, {"drop": None}])},
            {"rule": dict(t, chain=chain, handle=h + 2, expr=[_m(_p("ip", "daddr"), "@forbidden_v4"), CNT, {"drop": None}])},
            {"rule": dict(t, chain=chain, handle=h + 3, expr=[_m(_p("ip6", "daddr"), "@forbidden_v6"), CNT, {"drop": None}])}]


def listing(uid=UID):
    t = {"family": "inet", "table": EG.TABLE}
    lo, hi = ID.subid_range(uid)
    return {"nftables": [
        {"metainfo": {"version": "1.0.9", "json_schema_version": 1}},
        {"table": {"family": "inet", "name": EG.TABLE, "handle": 9}},
        {"set": dict(t, name="forbidden_v4", type="ipv4_addr", handle=1, flags=["interval"], elem=[_elem(n) for n in v4])},
        {"set": dict(t, name="forbidden_v6", type="ipv6_addr", handle=2, flags=["interval"], elem=[_elem(n) for n in v6])},
        {"chain": dict(t, name="output", handle=3, type="filter", hook="output", prio=0, policy="accept")},
        {"chain": dict(t, name="service_identity", handle=4)},
        {"chain": dict(t, name="canary", handle=5)},
        {"rule": dict(t, chain="output", handle=6, expr=[_m({"meta": {"key": "skuid"}}, {"set": [uid, {"range": [lo, hi]}]}),
                                                          CNT, {"jump": {"target": "service_identity"}}])},
        {"rule": dict(t, chain="output", handle=7, expr=[_m({"meta": {"key": "mark"}}, EG.CANARY_MARK), CNT,
                                                          {"jump": {"target": "canary"}}])}]
        + _policy(t, "service_identity", 10) + _policy(t, "canary", 20)}


C.check("the exact listing passes", EG.judge_structure(listing(), UID), [])
alt = listing()
alt["nftables"][2]["set"]["elem"] = [{"range": [str(n.network_address), str(n.broadcast_address)]} for n in v4]
alt["nftables"][4]["chain"]["prio"] = "filter"
alt["nftables"][7]["rule"]["expr"][0]["match"]["right"] = {"set": [{"range": [str(SLO), str(SHI)]}, str(UID)]}
alt["nftables"][7]["rule"]["expr"][0]["match"]["op"] = "in"
C.check("an equivalent listing passes (range elements, a named priority, the uid set reordered, as strings, op `in`)",
        EG.judge_structure(alt, UID), [])


def rules(lst, chain):
    return [i for i, it in enumerate(lst["nftables"]) if "rule" in it and it["rule"]["chain"] == chain]


def mutate(fn):
    lst = copy.deepcopy(listing())
    fn(lst)
    return lst


R = lambda lst, i: lst["nftables"][i]["rule"]  # noqa: E731
NEG = [
    ("the skuid jump removed", lambda l_: l_["nftables"].pop(7)),
    ("the jump for the uid only (the subordinate range left out, review M1)",
     lambda l_: R(l_, 7)["expr"][0]["match"].update(right=UID)),
    ("the jump for another uid", lambda l_: R(l_, 7)["expr"][0]["match"]["right"]["set"].__setitem__(0, UID + 1)),
    ("the jump for a narrower subordinate range",
     lambda l_: R(l_, 7)["expr"][0]["match"]["right"]["set"].__setitem__(1, {"range": [SLO, SHI - 1]})),
    ("the canary-mark jump removed", lambda l_: l_["nftables"].pop(8)),
    ("the canary jumping into service_identity (its packets would count as the service's)",
     lambda l_: R(l_, 8)["expr"][2].update(jump={"target": "service_identity"})),
    ("the drops before the resolver accept",
     lambda l_: l_["nftables"].__setitem__(slice(9, 13), [l_["nftables"][11], l_["nftables"][12], l_["nftables"][9],
                                                          l_["nftables"][10]])),
    ("an extra accept before the drops",
     lambda l_: l_["nftables"].insert(10, {"rule": dict(R(l_, 9), handle=99, expr=[_m(_p("ip", "daddr"), "192.168.5.2"),
                                                                                    {"accept": None}])})),
    ("a TCP resolver exception added",
     lambda l_: l_["nftables"].insert(10, {"rule": dict(R(l_, 9), handle=98, expr=[_m(_p("ip", "daddr"), "127.0.0.53"),
                                                                                    _m(_p("tcp", "dport"), 53), CNT,
                                                                                    {"accept": None}])})),
    ("the resolver exception widened to every port", lambda l_: R(l_, 9)["expr"].pop(1)),
    ("the resolver exception on another address", lambda l_: R(l_, 9)["expr"][0]["match"].update(right="192.168.5.3")),
    ("the local-address drop removed (review M2)", lambda l_: l_["nftables"].pop(10)),
    ("the local-address drop without `local`",
     lambda l_: R(l_, 10)["expr"][0]["match"].update(right={"set": ["broadcast", "anycast", "multicast"]})),
    ("the v4 drop changed to accept", lambda l_: R(l_, 11)["expr"].__setitem__(2, {"accept": None})),
    ("the v6 drop removed", lambda l_: l_["nftables"].pop(12)),
    ("a log statement added to a drop", lambda l_: R(l_, 11)["expr"].insert(1, {"log": {"prefix": "x"}})),
    ("the canary chain's v4 drop changed (the canary would test other rules)",
     lambda l_: R(l_, 15)["expr"].__setitem__(2, {"accept": None})),
    ("the canary chain missing", lambda l_: l_["nftables"].pop(6)),
    ("the output chain's policy drop (a different policy, even if stricter)",
     lambda l_: l_["nftables"][4]["chain"].update(policy="drop")),
    ("the output chain on the input hook", lambda l_: l_["nftables"][4]["chain"].update(hook="input")),
    ("the output chain at another priority", lambda l_: l_["nftables"][4]["chain"].update(prio=100)),
    ("the service chain made a base chain", lambda l_: l_["nftables"][5]["chain"].update(hook="output", policy="accept")),
    ("the canary chain made a base chain", lambda l_: l_["nftables"][6]["chain"].update(hook="output", policy="accept")),
    ("an extra chain", lambda l_: l_["nftables"].append({"chain": {"family": "inet", "table": EG.TABLE, "name": "x"}})),
    ("an extra set", lambda l_: l_["nftables"].append({"set": {"family": "inet", "table": EG.TABLE, "name": "x",
                                                               "type": "ipv4_addr", "flags": ["interval"], "elem": []}})),
    ("the v4 set missing 192.168.0.0/16",
     lambda l_: l_["nftables"][2]["set"].update(elem=[e for e in l_["nftables"][2]["set"]["elem"]
                                                      if e != {"prefix": {"addr": "192.168.0.0", "len": 16}}])),
    ("the v4 set also blocking a global range (1.1.1.0/24)",
     lambda l_: l_["nftables"][2]["set"]["elem"].append({"prefix": {"addr": "1.1.1.0", "len": 24}})),
    ("the v6 set missing the IPv4-mapped range",
     lambda l_: l_["nftables"][3]["set"].update(elem=[e for e in l_["nftables"][3]["set"]["elem"]
                                                      if e != {"prefix": {"addr": "::ffff:0.0.0.0", "len": 96}}])),
    ("the v4 set not an interval set", lambda l_: l_["nftables"][2]["set"].update(flags=[])),
    ("a rule in another table", lambda l_: l_["nftables"].append({"rule": dict(R(l_, 11), table="other")})),
    ("a rule in an unexpected chain", lambda l_: l_["nftables"].append({"rule": dict(R(l_, 11), chain="x")})),
]
for desc, fn in NEG:
    C.true("structure refuses %s" % desc, EG.judge_structure(mutate(fn), UID) != [])
C.true("the v6 set's mapped element has the form the negative case removes",
       {"prefix": {"addr": "::ffff:0.0.0.0", "len": 96}} in [_elem(n) for n in v6])
C.true("structure refuses a listing for another uid", EG.judge_structure(listing(), UID + 1) != [])
C.true("structure refuses a non-listing", EG.judge_structure({"x": 1}, UID) != [])
C.true("structure refuses an unrecognised set element", EG.judge_structure(
    mutate(lambda l_: l_["nftables"][2]["set"]["elem"].append({"set": ["x"]})), UID) != [])

# ── 3. the canary ────────────────────────────────────────────────────────────────────────────────────────────────
print("# 3. canary")
OK = {"v4": "eperm", "v6": "eperm", "v6_mapped": "eperm", "resolver": "answered", "resolver_tcp": "eperm"}
C.check("all refused locally, the resolver answers over UDP, TCP to it refused: no problem", EG.judge_canary(OK), [])
C.check("no IPv6 path at all is not a failure (nothing can leave either)",
        EG.judge_canary(dict(OK, v6="no_route", v6_mapped="no_ipv6")), [])
for name, got in (("v4", "connected"), ("v4", "timeout"), ("v4", "no_route"), ("v4", "refused"), ("v6", "connected"),
                  ("v6", "timeout"), ("v6_mapped", "connected"), ("resolver", "eperm"), ("resolver", "timeout"),
                  ("resolver", "malformed"), ("resolver_tcp", "connected"), ("resolver_tcp", "timeout"), ("v4", None),
                  ("resolver_tcp", None)):
    C.true("canary refuses %s=%s" % (name, got), EG.judge_canary(dict(OK, **{name: got})) != [])
seen, dseen = [], []
got = EG.run_canary(lambda fam, addr, port, **kw: seen.append((fam, addr, port)) or "eperm",
                    lambda addr, port, **kw: dseen.append((addr, port)) or "answered")
C.check("run_canary probes the three documentation targets on port 9, then TCP to the resolver", seen,
        [(socket.AF_INET, "192.0.2.1", 9), (socket.AF_INET6, "2001:db8::1", 9), (socket.AF_INET6, "::ffff:192.0.2.1", 9),
         (socket.AF_INET, "127.0.0.53", 53)])
C.check("... and one UDP DNS query to the resolver", dseen, [("127.0.0.53", 53)])
C.check("... and returns one word per probe", got, OK)
C.true("the DNS canary asks for `localhost` only (answered by resolved itself: nothing of the node leaves)",
       b"\x09localhost\x00" in EG.DNS_QUERY and len(EG.DNS_QUERY) == 12 + 11 + 4)

# ── 4. resolver and gateways ─────────────────────────────────────────────────────────────────────────────────────
print("# 4. resolver, gateways")
RESOLV = "# managed by systemd-resolved\nnameserver 127.0.0.53\noptions edns0 trust-ad\nsearch example.internal\n"
C.check("nameservers: only the nameserver addresses (search domains are never kept)", EG.nameservers(RESOLV), ["127.0.0.53"])
RU = 991
SR = [("systemd-resolve", RU)]
C.check("resolver: the stub, owned by systemd-resolved on UDP and TCP -> no problem",
        EG.judge_resolver(["127.0.0.53"], SR, SR, RU), [])
for desc, args in (("a second nameserver", (["127.0.0.53", "192.168.5.3"], SR, SR, RU)),
                   ("the hypervisor resolver instead", (["192.168.5.3"], SR, SR, RU)),
                   ("no nameserver", ([], SR, SR, RU)),
                   ("no UDP listener", (["127.0.0.53"], [], SR, RU)), ("no TCP listener", (["127.0.0.53"], SR, [], RU)),
                   ("a listener of another process", (["127.0.0.53"], [("dnsmasq", RU)], SR, RU)),
                   ("a listener of the service uid", (["127.0.0.53"], [("systemd-resolve", 401)], SR, RU)),
                   ("a second owner beside resolved", (["127.0.0.53"], SR + [("python3", 401)], SR, RU)),
                   ("no systemd-resolve account", (["127.0.0.53"], SR, SR, None))):
    C.true("resolver refuses %s" % desc, EG.judge_resolver(*args) != [])
UDP = ("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode ref pointer drops\n"
       "  1: 3500007F:0035 00000000:0000 07 00000000:00000000 00:00000000 00000000   991        0 1111 2 0 0\n"
       "  2: 0100007F:0035 00000000:0000 07 00000000:00000000 00:00000000 00000000     0        0 2222 2 0 0\n")
TCP = ("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
       "   0: 3500007F:0035 00000000:0000 0A 00000000:00000000 00:00000000 00000000   991        0 3333 1 0\n"
       "   1: 3500007F:0035 0100007F:D431 01 00000000:00000000 00:00000000 00000000   991        0 4444 1 0\n")
C.check("UDP listener inodes: exactly 127.0.0.53:53", EG.listener_inodes(UDP, tcp=False), ["1111"])
C.check("TCP listener inodes: LISTEN only (an established socket is not the listener)", EG.listener_inodes(TCP, tcp=True),
        ["3333"])
RT4 = ("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
       "eth0\t00000000\t0205A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
       "eth0\t0005A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n")
RT6 = ("00000000000000000000000000000000 00 00000000000000000000000000000000 00 fe800000000000000000000000000001 "
       "00000400 00000001 00000000 00000003 eth0\n"
       "fe800000000000000000000000000000 40 00000000000000000000000000000000 00 00000000000000000000000000000000 "
       "00000100 00000001 00000000 00000001 eth0\n")
C.check("default gateways: 192.168.5.2 and fe80::1 (little-endian v4, the v6 next hop)", EG.default_gateways(RT4, RT6),
        ["192.168.5.2", "fe80::1"])
C.check("gateways inside the forbidden ranges: no problem", EG.judge_gateways(["192.168.5.2", "fe80::1"]), [])
C.true("a global default gateway is refused (its host side would not be covered)", EG.judge_gateways(["203.0.114.1"]) != [])

# ── 5. status ────────────────────────────────────────────────────────────────────────────────────────────────────
print("# 5. status")
NOW = 1_800_000_000.0
rec = EG.status_record(UID, NOW, OK, ["192.168.5.3"])
raw = json.dumps(rec).encode()
C.check("a fresh status for this uid and policy -> proceed", EG.judge_status(raw, UID, NOW + 3), None)
for desc, data, uid, now, want in (
        ("not JSON", b"{", UID, NOW, "status_unreadable"),
        ("another schema", json.dumps(dict(rec, schema=2)).encode(), UID, NOW, "status_not_enforced"),
        ("a result other than enforced", json.dumps(dict(rec, result="failed")).encode(), UID, NOW, "status_not_enforced"),
        ("another uid", raw, UID + 1, NOW, "status_other_uid"),
        ("another policy (an older ruleset)", json.dumps(dict(rec, policy_digest="0" * 64)).encode(), UID, NOW,
         "policy_mismatch"),
        ("older than STATUS_MAX_AGE_S (the timer stopped)", raw, UID, NOW + EG.STATUS_MAX_AGE_S + 1, "status_stale"),
        ("from the future", raw, UID, NOW - EG.STATUS_MAX_SKEW_S - 1, "status_from_future"),
        ("a boolean time", json.dumps(dict(rec, verified_at=True)).encode(), UID, NOW, "status_not_enforced")):
    C.check("status refuses %s" % desc, EG.judge_status(data, uid, now), want)


def raiser(reason):
    def r(_p):
        raise NodeError("install_unsafe", "x", "", {"reason": reason})
    return r


C.check("read_status: a missing file -> status_missing", EG.read_status(NOW, UID, reader=raiser("missing")), "status_missing")
C.check("read_status: an unsafe file (owner, mode, symlink) -> status_unsafe",
        EG.read_status(NOW, UID, reader=raiser("owner")), "status_unsafe")
C.check("read_status: through the protected reader, owners root only, in the guard's RuntimeDirectory",
        EG.read_status(NOW, UID, reader=lambda p: raw if p == "/run/wellforge-egress-guard/status.json" else b""), None)
ROOT = T.make_tmp()
try:
    d = os.path.join(ROOT, "g")
    os.mkdir(d, 0o755)
    with open(os.path.join(d, "status.json"), "wb") as f:
        f.write(raw)
    C.check("read_status through config.read_protected: a file not owned by root -> status_unsafe",
            EG.read_status(NOW, UID, path=os.path.join(d, "status.json")), "status_unsafe" if os.geteuid() != 0 else None)
finally:
    T.cleanup(ROOT)


# ── 6. apply / check through a fake host ─────────────────────────────────────────────────────────────────────────
print("# 6. apply, check, fail closed")


class Host:
    def __init__(self, *, nft_load=0, nft_list=0, lst=None, canary=None, resolv=RESOLV, owners=None, write_error=None,
                 subuid=None, upstream=None, raise_on=None, run_raises=False):
        self.cmds, self.writes, self.removed, self.slept = [], [], 0, []
        self.nft_load, self.nft_list, self.lst = nft_load, nft_list, lst if lst is not None else listing()
        self.canary = canary or OK
        self.files = {"/etc/resolv.conf": resolv, "/proc/net/udp": UDP, "/proc/net/tcp": TCP, "/proc/net/route": RT4,
                      "/proc/net/ipv6_route": RT6, "/run/systemd/resolve/resolv.conf": "nameserver 192.168.5.3\nsearch x\n",
                      "/etc/subuid": "ubuntu:100000:65536\nwellforge:%d:65536\n" % SLO}
        self.owners = owners if owners is not None else SR
        self.write_error = write_error
        if subuid is not None:
            self.files["/etc/subuid"] = subuid
        if upstream is not None:
            self.files["/run/systemd/resolve/resolv.conf"] = upstream
        self.raise_on, self.run_raises = raise_on, run_raises

    wall = staticmethod(lambda: NOW)

    def run(self, argv, data=None):
        self.cmds.append((argv, data))
        if self.run_raises and argv[0] == EG.NFT:
            raise FileNotFoundError(argv[0])
        if argv[:2] == [EG.NFT, "-f"]:
            return self.nft_load, "", "err" if self.nft_load else ""
        if argv[:2] == [EG.NFT, "-j"]:
            return self.nft_list, json.dumps(self.lst), ""
        return 0, "", ""

    def read(self, path):
        if path == self.raise_on:
            raise KeyError(path)                   # not an OSError: an unexpected failure inside verify
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def connect(self, fam, addr, port, **kw):
        return self.canary["resolver_tcp" if port == 53 else {"192.0.2.1": "v4", "2001:db8::1": "v6"}.get(addr, "v6_mapped")]

    def dns(self, addr, port, **kw):
        return self.canary["resolver"]

    def sleep(self, s_):
        self.slept.append(s_)

    def user_name(self, uid):
        return "wellforge" if uid == UID else None

    def socket_owners(self, inodes):
        return list(self.owners) if inodes else []

    user_uid = staticmethod(lambda name: RU if name == "systemd-resolve" else None)

    def write_status(self, r):
        if self.write_error:
            raise self.write_error
        self.writes.append(r)

    def remove_status(self):
        self.removed += 1


STOPS = [[EG.SYSTEMCTL, "stop", "--no-block", u] for u in ("wellforge-node.service", "user@401.service",
                                                          "wellforge-egress-guard.service")]


def stops(h):
    return [a for a, _d in h.cmds if a[0] == EG.SYSTEMCTL]


log = []
h = Host()
C.true("apply: loads the rendered ruleset through `nft -f -`, verifies, writes the status, no stop",
       EG.apply(h, UID, lambda *a: log.append(a)) and h.cmds[0] == ([EG.NFT, "-f", "-"], rs.encode())
       and len(h.writes) == 1 and h.writes[0]["policy_digest"] == EG.policy_digest(UID) and stops(h) == [])
C.check("the status records the canary words and the resolver's upstream addresses only (no search domain)",
        (h.writes[0]["canary"], h.writes[0]["resolver_upstream"], "search" in json.dumps(h.writes[0])),
        (OK, ["192.168.5.3"], False))
h = Host(nft_load=1)
C.true("apply: an nft load failure writes nothing, removes any status, never verifies",
       not EG.apply(h, UID, lambda *a: None) and h.writes == [] and h.removed == 1 and len(h.cmds) == 1)
h = Host(canary=dict(OK, v4="connected"))
C.true("apply: a canary that is not refused fails the unit, removes the status (the unit failing stops its dependents)",
       not EG.apply(h, UID, lambda *a: None) and h.writes == [] and h.removed == 1 and stops(h) == [])
h = Host()
C.true("check: an intact guard refreshes the status", EG.check(h, UID, lambda *a: None) and len(h.writes) == 1)
for desc, kw in (("the table gone (nft rc 1)", {"nft_list": 1}),
                 ("the skuid jump removed", {"lst": mutate(lambda l_: l_["nftables"].pop(6))}),
                 ("the canary reaching out", {"canary": dict(OK, v6_mapped="connected")}),
                 ("the resolver exception unreachable", {"canary": dict(OK, resolver="eperm")}),
                 ("resolv.conf naming the hypervisor resolver", {"resolv": "nameserver 192.168.5.3\n"}),
                 ("the stub listener taken by another process", {"owners": [("dnsmasq", RU)]}),
                 ("the status directory gone (the guard unit was stopped)", {"write_error": NodeError("install_unsafe", "x")}),
                 ("TCP to the resolver reachable (no TCP exception may exist)", {"canary": dict(OK, resolver_tcp="connected")}),
                 ("a second subordinate range of the account outside the guarded one (review M1)",
                  {"subuid": "wellforge:%d:65536\nwellforge:2000000:65536\n" % SLO}),
                 ("a subordinate range by uid beyond the guarded one", {"subuid": "401:%d:70000\n" % SLO}),
                 ("no upstream server for the stub (review L5)", {"upstream": ""}),
                 ("the verification raising unexpectedly (review M3)", {"raise_on": "/proc/net/route"})):
    h = Host(**kw)
    lines = []
    ok = EG.check(h, UID, lambda *a: lines.append(a))
    C.true("check fails closed on %s: status removed, the node, the user manager and the guard stopped, refusal logged" % desc,
           not ok and h.removed >= 1 and stops(h) == STOPS and h.writes == [] and any(o == "refused" for _k, o, _d in lines))

h = Host(run_raises=True)
C.true("apply: nft missing (an exception) is a refusal, never an escape (review M3)",
       EG.apply(h, UID, lambda *a: None) is False and h.writes == [] and h.removed == 1)
h = Host(nft_list=0)
C.true("check: an intact guard with the subordinate range by name and another account's range passes",
       EG.check(h, UID, lambda *a: None))


class Booting(Host):
    """systemd-resolved not ready for the first `n` verifications (QE S1: the guard at boot)."""
    def __init__(self, n, **kw):
        super().__init__(**kw)
        self.n = n

    def socket_owners(self, inodes):
        if self.n > 0:
            self.n -= 1
            return []
        return super().socket_owners(inodes)


h = Booting(4)                                     # two socket_owners calls per verify: two failed verifications
C.true("apply: retries while the resolver starts, then verifies and writes the status",
       EG.apply(h, UID, lambda *a: None) and len(h.writes) == 1 and h.slept == [EG.APPLY_RETRY_S] * 2 and stops(h) == [])
h = Booting(10 ** 6)
C.true("apply: a resolver that never comes up fails after a bounded wait (no status, the unit fails)",
       not EG.apply(h, UID, lambda *a: None) and h.writes == [] and len(h.slept) == EG.APPLY_ATTEMPTS - 1
       and EG.APPLY_ATTEMPTS * EG.APPLY_RETRY_S <= 60)

# the CLI refuses outside Linux and without root
from forgenode import cli as CLI  # noqa: E402
from forgenode.layout import Layout  # noqa: E402
cfg = T.sample_config("linux")
C.raises("cli: egress-guard is refused for a non-root caller", "not_root",
         lambda: CLI._egress_guard(Layout("linux"), cfg, "check", host=Host(), euid=1000))
C.raises("cli: egress-guard is refused on macOS", "unsupported_platform",
         lambda: CLI._egress_guard(Layout("darwin"), cfg, "check", host=Host(), euid=0))

# ── Lima defence in depth (the macOS node's template) ────────────────────────────────────────────────────────────
TPL = os.path.join(HERE, "..", "..", "config", "node", "lima", "wellforge-node.yaml")
with open(TPL, encoding="utf-8") as f:
    tpl = [ln for ln in f.read().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
C.true("Lima template: networkOpts.hostLoopback is false (defence in depth beside the guard)",
       "networkOpts:" in tpl and tpl[tpl.index("networkOpts:") + 1] == "  hostLoopback: false")
C.true("Lima template: requires Lima >= 2.3.0 (hostLoopback's first release), still the vz backend",
       "minimumLimaVersion: 2.3.0" in tpl and "vmType: vz" in tpl)

# ── real kernel (CI runner: Linux, root, nft) ────────────────────────────────────────────────────────────────────
print("# 7. real nft")
REAL = (sys.platform.startswith("linux") and os.geteuid() == 0 and shutil.which("nft") and os.path.exists(EG.NFT)
        and os.environ.get("WF_EGRESS_GUARD_REAL") == "1")
if not REAL:
    print("  real nft: SKIPPED: not a verification (needs Linux, root, nft and WF_EGRESS_GUARD_REAL=1)")
else:
    TUID = 499                                        # an unassigned uid in the installer's range: matching is by socket owner
    TLO, THI = ID.subid_range(TUID)
    host = EG.RealHost()
    try:
        rc, _o, err = host.run([EG.NFT, "-f", "-"], EG.ruleset(TUID).encode())
        C.check("real: the rendered ruleset loads (%s)" % err.strip()[:200], rc, 0)
        rc, out, _e = host.run([EG.NFT, "-j", "list", "table", EG.FAMILY, EG.TABLE])
        C.check("real: the REAL nft -j listing passes the structure judge", EG.judge_structure(json.loads(out), TUID), [])
        C.true("real: ... and fails it for another uid", EG.judge_structure(json.loads(out), TUID + 1) != [])
        can = EG.run_canary()
        C.true("real: the marked canaries are refused locally with EPERM, TCP to the stub too (%s)" % can,
               can["v4"] == "eperm" and can["v6"] in ("eperm", "no_ipv6", "no_route")
               and can["v6_mapped"] in ("eperm", "no_ipv6", "no_route") and can["resolver_tcp"] == "eperm")
        if os.path.exists("/run/systemd/resolve/stub-resolv.conf"):
            C.check("real: a marked DNS query over UDP passes the exception to the stub", can["resolver"], "answered")
        rc, out, _e = host.run([EG.NFT, "-j", "list", "table", EG.FAMILY, EG.TABLE])
        cnt = {r["rule"]["chain"]: [e["counter"]["packets"] for e in r["rule"]["expr"] if "counter" in e][0]
               for r in json.loads(out)["nftables"] if "rule" in r and r["rule"]["chain"] == "output"}
        svc_pk = [e["counter"]["packets"] for r in json.loads(out)["nftables"] if "rule" in r
                  and r["rule"]["chain"] == "service_identity" for e in r["rule"]["expr"] if "counter" in e]
        C.true("real: the canary counts in its own chain, never in service_identity (QE B1): %s" % svc_pk, cnt and sum(svc_pk) == 0)
        probe = ("import socket,sys,os\nos.setgid(%d); os.setuid(%d)\nout=[]\n"
                 "for a,p in (('192.0.2.1',9),('127.0.0.1',9),('10.0.2.2',22)):\n"
                 "  s=socket.socket(); s.settimeout(2)\n"
                 "  try: s.connect((a,p)); out.append('connected')\n"
                 "  except PermissionError: out.append('eperm')\n"
                 "  except OSError as e: out.append(str(e.errno))\n"
                 "print(','.join(out))\n") % (TUID, TUID)
        p = subprocess.run([sys.executable, "-I", "-c", probe], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        C.check("real: a process of the matched uid gets EPERM towards 192.0.2.1, 127.0.0.1 and 10.0.2.2 (no packet leaves)",
                p.stdout.decode().strip(), "eperm,eperm,eperm")
        for sub in (TLO, THI):
            p = subprocess.run([sys.executable, "-I", "-c", probe.replace("os.setgid(%d); os.setuid(%d)" % (TUID, TUID),
                                                                          "os.setgid(%d); os.setuid(%d)" % (sub, sub))],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            C.check("real: a process of subordinate uid %d gets EPERM too (review M1)" % sub, p.stdout.decode().strip(),
                    "eperm,eperm,eperm")
        p = subprocess.run([sys.executable, "-I", "-c", probe.replace("os.setgid(%d); os.setuid(%d)" % (TUID, TUID),
                                                                      "os.setgid(%d); os.setuid(%d)" % (THI + 1, THI + 1))],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        C.true("real: negative control: the uid just past the subordinate range is not matched",
               "eperm" not in p.stdout.decode())
        p = subprocess.run([sys.executable, "-I", "-c", probe.replace("os.setgid(%d); os.setuid(%d)" % (TUID, TUID), "pass")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        C.true("real: negative control: root (another uid, no mark) is not matched by the guard",
               "eperm" not in p.stdout.decode())
    finally:
        host.run([EG.NFT, "delete", "table", EG.FAMILY, EG.TABLE])
        rc, _o, _e = host.run([EG.NFT, "list", "table", EG.FAMILY, EG.TABLE])
        C.true("real: the table is removed again", rc != 0)
C.done()
