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
import time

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
C.check("the v6 set is the relay's FORBIDDEN_V6 plus the guard-only 2001::/23 remainder, collapsed", v6,
        sorted(ipaddress.collapse_addresses(ER.FORBIDDEN_V6 + EG._guard_extra_v6()),
               key=lambda n: (int(n.network_address), n.prefixlen)))
C.true("every relay FORBIDDEN_V6 range is inside the guard's v6 set (the relay table is never narrowed)",
       all(any(r.subnet_of(g) for g in v6) for r in ER.FORBIDDEN_V6))
C.true("no element overlaps another (nft interval sets refuse overlaps)",
       all(not a.overlaps(b) for i, a in enumerate(v4 + v6) for b in (v4 + v6)[i + 1:] if a.version == b.version))


def blocked(addr):
    a = ipaddress.ip_address(addr)
    return any(a in n for n in (v4 if a.version == 4 else v6))


# Coverage against the relay's effective policy (explicit tables + `not is_global`): every non-global sample of every
# special-purpose network the running interpreter knows must be dropped by the guard; the IANA globally-reachable
# exceptions must not be (the guard never refuses what the relay may splice). Negative control: without the guard-only
# extras, 2001::/23 samples are missed.
def _samples():
    for cls in (ipaddress._IPv4Constants, ipaddress._IPv6Constants):
        nets = list(getattr(cls, "_private_networks", [])) + [getattr(cls, x, None) for x in (
            "_reserved_network", "_multicast_network", "_linklocal_network", "_sitelocal_network", "_loopback_network")]
        for n in (ipaddress.ip_network(n) for n in nets if n is not None):
            lo, hi = int(n.network_address), int(n.broadcast_address)
            for i in sorted({lo, hi, (lo + hi) // 2, min(lo + 1, hi), max(hi - 1, lo)}):
                yield n, (ipaddress.IPv4Address(i) if n.version == 4 else ipaddress.IPv6Address(i))


def _missed(nets4, nets6):
    return sorted({str(n) for n, a in _samples()
                   if not a.is_global and not any(a in m for m in (nets4 if a.version == 4 else nets6))})


C.check("coverage: every non-global special-purpose sample is dropped by the guard", _missed(v4, v6), [])
C.check("coverage negative control: the relay table alone misses 2001::/23 samples",
        "2001::/23" in _missed(v4, list(ipaddress.collapse_addresses(ER.FORBIDDEN_V6))), True)
for addr in ("2001:2::1", "2001:10::1", "2001:1::3", "2001:40::1", "2001:1ff:ffff::1"):
    C.true("guard-only extra dropped: %s (non-global, inside 2001::/23)" % addr,
           any(ipaddress.ip_address(addr) in n for n in v6))
for addr in ("2001:1::1", "2001:1::2", "2001:3::1", "2001:4:112::1", "2001:20::1", "2001:2f::1", "2001:30::1",
             "2001:200::1"):
    C.true("IANA globally reachable, not dropped by the guard: %s" % addr,
           not any(ipaddress.ip_address(addr) in n for n in v6))


_UM = "user@%d.service" % UID
_RD = EG.runtime_dir_unit(UID)
WOK = {"enabled": "enabled", "user_requires": "basic.target %s" % EG.GUARD_UNIT,
       "node_requires": "%s %s" % (EG.GUARD_UNIT, _UM), "rtdir_partof": EG.GUARD_UNIT,
       "guard_before": "%s %s" % (_UM, EG.NODE_UNIT), "node_after": "network.target %s %s" % (EG.GUARD_UNIT, _UM),
       "reload": {EG.GUARD_UNIT: "no", _UM: "no", EG.NODE_UNIT: "no", _RD: "no"}}
C.check("wiring: enabled, required by both, ordered before both, reloaded", EG.judge_wiring(WOK, UID), [])
for desc, ch in (("enabled-runtime is not enabled (a runtime link does not survive a reboot)", {"enabled": "enabled-runtime"}),
                 ("static is not enabled", {"enabled": "static"}),
                 ("an unreadable Requires", {"user_requires": None}),
                 ("the guard not ordered before the user manager (Requires alone starts both in parallel)",
                  {"guard_before": EG.NODE_UNIT}),
                 ("the guard not ordered before the node", {"guard_before": _UM}),
                 ("the node not ordered after the guard", {"node_after": "network.target %s" % _UM}),
                 ("the guard's loaded config differs from disk (NeedDaemonReload yes)",
                  {"reload": dict(WOK["reload"], **{EG.GUARD_UNIT: "yes"})}),
                 ("the node needs a daemon-reload", {"reload": dict(WOK["reload"], **{EG.NODE_UNIT: "yes"})}),
                 ("NeedDaemonReload unread for the user manager", {"reload": {EG.GUARD_UNIT: "no", EG.NODE_UNIT: "no"}}),
                 ("a near-miss name in Before", {"guard_before": "%s.bak %s" % (_UM, EG.NODE_UNIT)}),
                 # §7.64: the node requires and follows the user manager; the runtime directory is part of the guard
                 ("the node only Wants the user manager (no Requires)", {"node_requires": EG.GUARD_UNIT}),
                 ("the node not ordered after the user manager", {"node_after": "network.target %s" % EG.GUARD_UNIT}),
                 ("the runtime directory not part of the guard", {"rtdir_partof": ""}),
                 ("the runtime directory's PartOf unreadable", {"rtdir_partof": None}),
                 ("the runtime directory part of another unit", {"rtdir_partof": "wellforge-node.service"}),
                 ("another uid's runtime directory part of the guard (a near-miss is not this uid's)",
                  {"rtdir_partof": "%s.bak" % EG.GUARD_UNIT}),
                 ("the runtime directory needs a daemon-reload", {"reload": dict(WOK["reload"], **{_RD: "yes"})}),
                 ("NeedDaemonReload unread for the runtime directory",
                  {"reload": {EG.GUARD_UNIT: "no", _UM: "no", EG.NODE_UNIT: "no"}})):
    C.check("wiring: %s -> exactly one problem" % desc, len(EG.judge_wiring(dict(WOK, **ch), UID)), 1)
C.true("§7.64: the runtime-directory drop-in is this uid's alone and names the guard as PartOf",
       EG.runtime_dir_dropin(UID) == "/etc/systemd/system/user-runtime-dir@%d.service.d/zz-wellforge-guard.conf" % UID
       and "[Unit]\nPartOf=%s\n" % EG.GUARD_UNIT in EG.RUNTIME_DIR_DROPIN_TEXT
       and "user-runtime-dir@.service" not in EG.runtime_dir_dropin(UID))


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
C.true("canary targets are documentation or the node's own loopback addresses only: no probe targets the host side",
       all(ipaddress.ip_address(a) in ipaddress.ip_network("192.0.2.0/24") or
           ipaddress.ip_address(a) in ipaddress.ip_network("2001:db8::/32") or a in ("::ffff:192.0.2.1", "127.0.0.1", "::1")
           for _n, _f, a, _r in EG.CANARY_TARGETS))


# ── 2. structure ─────────────────────────────────────────────────────────────────────────────────────────────────
print("# 2. structure")


def _elem(n):
    return str(n.network_address) if n.prefixlen == n.max_prefixlen else {"prefix": {"addr": str(n.network_address),
                                                                                       "len": n.prefixlen}}


def _is_mapped(e):
    return isinstance(e, dict) and "prefix" in e and ipaddress.ip_network(
        "%s/%d" % (e["prefix"]["addr"], e["prefix"]["len"])) == ipaddress.ip_network("::ffff:0:0/96")


def _m(left, right):
    return {"match": {"op": "==", "left": left, "right": right}}


def _p(proto, field):
    return {"payload": {"protocol": proto, "field": field}}


CNT = {"counter": {"packets": 3, "bytes": 180}}


def _c(counts, rule):
    return {"counter": {"packets": (counts or {}).get(rule, 3), "bytes": 180}}


def _policy(t, chain, h, counts=None):
    return [{"rule": dict(t, chain=chain, handle=h, expr=[_m(_p("ip", "daddr"), "127.0.0.53"), _m(_p("udp", "dport"), 53),
                                                          _c(counts, "accept_resolver"), {"accept": None}])},
            {"rule": dict(t, chain=chain, handle=h + 1, expr=[_m({"fib": {"result": "type", "flags": ["daddr"]}},
                                                                 {"set": ["local", "broadcast", "anycast", "multicast"]}),
                                                              _c(counts, "drop_local"), {"drop": None}])},
            {"rule": dict(t, chain=chain, handle=h + 2, expr=[_m(_p("ip", "daddr"), "@forbidden_v4"), _c(counts, "drop_v4"),
                                                              {"drop": None}])},
            {"rule": dict(t, chain=chain, handle=h + 3, expr=[_m(_p("ip6", "daddr"), "@forbidden_v6"), _c(counts, "drop_v6"),
                                                              {"drop": None}])}]


def listing(uid=UID, counts=None):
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
        + _policy(t, "service_identity", 10, (counts or {}).get("service_identity"))
        + _policy(t, "canary", 20, (counts or {}).get("canary"))}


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
                                                      if not _is_mapped(e)])),
    ("the v4 set not an interval set", lambda l_: l_["nftables"][2]["set"].update(flags=[])),
    ("a rule in another table", lambda l_: l_["nftables"].append({"rule": dict(R(l_, 11), table="other")})),
    ("a rule in an unexpected chain", lambda l_: l_["nftables"].append({"rule": dict(R(l_, 11), chain="x")})),
]
for desc, fn in NEG:
    C.true("structure refuses %s" % desc, EG.judge_structure(mutate(fn), UID) != [])
C.true("the v6 set's mapped element is present (the negative case removes it)", any(_is_mapped(_elem(n)) for n in v6))
C.true("the rendered ruleset is the same whatever str() of an IPv4-mapped network is (Python 3.12 vs 3.13)",
       "0000:0000:0000:0000:0000:ffff:0000:0000/96" in rs and "::ffff:0.0.0.0" not in rs and "::ffff:0:0" not in rs)
C.true("structure refuses a listing for another uid", EG.judge_structure(listing(), UID + 1) != [])
C.true("structure refuses a non-listing", EG.judge_structure({"x": 1}, UID) != [])
C.true("structure refuses an unrecognised set element", EG.judge_structure(
    mutate(lambda l_: l_["nftables"][2]["set"]["elem"].append({"set": ["x"]})), UID) != [])

# ── 3. the canary ────────────────────────────────────────────────────────────────────────────────────────────────
print("# 3. canary")
OK = {"v4": "eperm", "mapped": "eperm", "local4": "eperm", "local6": "eperm", "v6": "eperm", "resolver": "answered",
      "resolver_tcp": "timeout"}
Z = dict.fromkeys(EG.CANARY_RULES, 10)
FULL = {"accept_resolver": 11, "drop_local": 13, "drop_v4": 12, "drop_v6": 11}       # exactly what OK needs
C.check("all refused locally and each refusal counted by its rule, the resolver answers over UDP, TCP does not connect",
        EG.judge_canary(OK, Z, FULL), [])
C.check("TCP to the resolver refused with EPERM is as good as a timeout (QE re-review B-B: kernels differ)",
        EG.judge_canary(dict(OK, resolver_tcp="eperm"), Z, FULL), [])
C.check("no IPv6 at all is not a failure (nothing can leave either), and needs no IPv6 counts",
        EG.judge_canary(dict(OK, mapped="no_ipv6", local6="no_ipv6", v6="no_ipv6"), Z,
                        dict(FULL, drop_local=12, drop_v4=11, drop_v6=10)), [])
C.check("no route for the documentation IPv6 target is not a failure", EG.judge_canary(dict(OK, v6="no_route"), Z,
                                                                                         dict(FULL, drop_v6=10)), [])
for name, got in (("v4", "sent"), ("v4", "timeout"), ("v4", "no_route"), ("v4", "no_ipv6"), ("local4", "sent"),
                  ("local4", "no_route"), ("mapped", "sent"), ("mapped", "no_route"), ("local6", "sent"),
                  ("local6", "no_route"), ("v6", "sent"), ("resolver", "eperm"), ("resolver", "timeout"),
                  ("resolver", "malformed"), ("resolver_tcp", "connected"), ("resolver_tcp", "refused"), ("v4", None),
                  ("resolver_tcp", None), ("resolver", None)):
    C.true("canary refuses %s=%s" % (name, got), EG.judge_canary(dict(OK, **{name: got}), Z, FULL) != [])
for rule in EG.CANARY_RULES:
    C.true("refusals that rule %s did not count are not the guard's (one packet short fails)" % rule,
           EG.judge_canary(OK, Z, dict(FULL, **{rule: FULL[rule] - 1})) != [])
C.true("counters that could not be read fail", EG.judge_canary(OK, None, FULL) != [] and EG.judge_canary(OK, Z, None) != [])
C.check("chain_counters reads one policy chain's packets by rule, in order",
        EG.chain_counters(listing(counts={"canary": FULL}), "canary"), FULL)
C.check("... and the service chain separately", EG.chain_counters(listing(counts={"service_identity": Z}), "service_identity"), Z)
C.check("... a chain with a rule missing or a counter-less rule -> None",
        (EG.chain_counters(mutate(lambda l_: l_["nftables"].pop(rules(l_, "canary")[0])), "canary"),
         EG.chain_counters(mutate(lambda l_: R(l_, rules(l_, "canary")[2])["expr"].pop(1)), "canary"),
         EG.chain_counters({"nftables": "x"}, "canary")), (None, None, None))
seen, dseen, tseen = [], [], []
got = EG.run_canary(lambda fam, addr, port: seen.append((fam, addr, port)) or "eperm",
                    lambda addr, port, **kw: dseen.append((addr, port)) or "answered",
                    lambda fam, addr, port, **kw: tseen.append((fam, addr, port)) or "timeout")
C.check("run_canary sends UDP to the documentation and local targets on port 9 (never the host side)", seen,
        [(socket.AF_INET, "192.0.2.1", 9), (socket.AF_INET6, "::ffff:192.0.2.1", 9), (socket.AF_INET, "127.0.0.1", 9),
         (socket.AF_INET6, "::1", 9), (socket.AF_INET6, "2001:db8::1", 9)])
C.check("... one UDP DNS query and one TCP connect to the resolver", (dseen, tseen),
        ([("127.0.0.53", 53)], [(socket.AF_INET, "127.0.0.53", 53)]))
C.check("... and returns one word per probe", got, OK)
C.true("the DNS canary asks for `localhost` only (answered by resolved itself: nothing of the node leaves)",
       b"\x09localhost\x00" in EG.DNS_QUERY and len(EG.DNS_QUERY) == 12 + 11 + 4)
C.true("no canary target is on the host side, a private network or the metadata endpoints",
       not any(ipaddress.ip_address(a) in ipaddress.ip_network(n) for _n, _f, a, _r in EG.CANARY_TARGETS
               for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "169.254.0.0/16", "fd00::/8")))
print("# 3b. uid probe")
C.check("uid probe: the service uid and both ends of its subordinate range", EG.uid_probe_uids(UID), (UID, SLO, SHI))
UP = {str(u): "eperm" for u in (UID, SLO, SHI)}
C.check("uid probe: all refused and counted -> no problem", EG.judge_uid_probe(UP, {"drop_v4": 5}, {"drop_v4": 8}), [])
C.check("uid probe not run (None) -> nothing to judge", EG.judge_uid_probe(None, None, None), [])
for desc, res, b4, af in (("one uid sent (outside the dispatch)", dict(UP, **{str(SHI): "sent"}), {"drop_v4": 5}, {"drop_v4": 8}),
                          ("a probe that timed out", dict(UP, **{str(UID): "timeout"}), {"drop_v4": 5}, {"drop_v4": 8}),
                          ("refusals not counted by the service chain", UP, {"drop_v4": 5}, {"drop_v4": 7}),
                          ("counters unreadable", UP, None, {"drop_v4": 8})):
    C.true("uid probe fails on %s" % desc, EG.judge_uid_probe(res, b4, af) != [])
print("# 3c. resolver protocols")
PROTO = ("Global\n         Protocols: -LLMNR -mDNS -DNSOverTLS DNSSEC=no/unsupported\n  resolv.conf mode: stub\n\n"
         "Link 2 (eth0)\n    Current Scopes: DNS\n         Protocols: +DefaultRoute -LLMNR -mDNS -DNSOverTLS\n")
C.check("LLMNR and mDNS off globally and per link -> no problem", EG.judge_protocols(PROTO), [])
for desc, txt in (("LLMNR on globally", PROTO.replace("-LLMNR -mDNS -DNSOverTLS DNSSEC", "+LLMNR -mDNS -DNSOverTLS DNSSEC")),
                  ("mDNS on for a link", PROTO.replace("+DefaultRoute -LLMNR -mDNS", "+DefaultRoute -LLMNR +mDNS")),
                  ("no Protocols line at all", "Global\n  resolv.conf mode: stub\n"), ("empty output", "")):
    C.true("protocols fail on %s" % desc, EG.judge_protocols(txt) != [])
C.true("the guard's resolved drop-in turns both off", "LLMNR=no" in EG.RESOLVED_DROPIN_TEXT
       and "MulticastDNS=no" in EG.RESOLVED_DROPIN_TEXT and EG.RESOLVED_DROPIN.startswith("/etc/systemd/resolved.conf.d/"))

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
# §7.62: the shape a hosted runner image used (a local DNS proxy and a cloud resolver beside the stub; documentation
# addresses here) is refused as it must be: D1 requires the stub alone, so CI makes the runner the stub (ci.yml), not the guard
RUNNER = "nameserver 127.0.0.100\nnameserver 127.0.0.53\nnameserver 192.0.2.53\nsearch example.internal\n"
C.check("nameservers of a runner-shaped resolv.conf: all three, in order", EG.nameservers(RUNNER),
        ["127.0.0.100", "127.0.0.53", "192.0.2.53"])
C.true("resolver refuses a runner-shaped resolv.conf (a local proxy and a cloud resolver beside the stub)",
       any("not exactly 127.0.0.53" in x for x in EG.judge_resolver(EG.nameservers(RUNNER), SR, SR, RU)))
C.true("resolver refuses the stub listed twice", EG.judge_resolver(["127.0.0.53", "127.0.0.53"], SR, SR, RU) != [])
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
    C.check("read_status through config.read_protected: a file not owned by root, or in a temporary (world-writable) directory chain when run as root -> status_unsafe",
            EG.read_status(NOW, UID, path=os.path.join(d, "status.json")), "status_unsafe")
finally:
    T.cleanup(ROOT)


# ── 6. apply / check through a fake host ─────────────────────────────────────────────────────────────────────────
print("# 6. apply, check, fail closed")


class Host:
    """A fake root host whose nft listing carries live counters: every probe the fake kernel refuses is counted by the
    matching rule, as the real one does (unless count=False: a refusal that is not the guard's)."""
    def __init__(self, *, nft_load=0, nft_list=0, lst=None, canary=None, resolv=RESOLV, owners=None, write_error=None,
                 subuid=None, upstream=None, raise_on=None, run_raises=False, count=True, node_active=False, probe=None,
                 probe_count=True, proto=PROTO, resolvectl_rc=0, dropin_error=None, stop_rc=0, enabled="enabled\n",
                 user_requires=None, node_requires=None, show_rc=0, states=None,
                 remove_raises=False, props=None, stop_raises=0, marker=None, marker_error=None, idproc=0):
        self.cmds, self.writes, self.removed, self.slept, self.probed, self.dropins = [], [], 0, [], [], 0
        self.nft_load, self.nft_list, self.lst = nft_load, nft_list, lst
        self.canary = canary or OK
        self.counts = {"canary": dict(Z), "service_identity": dict(Z)}
        self.files = {"/etc/resolv.conf": resolv, "/proc/net/udp": UDP, "/proc/net/tcp": TCP, "/proc/net/route": RT4,
                      "/proc/net/ipv6_route": RT6, "/run/systemd/resolve/resolv.conf": "nameserver 192.168.5.3\nsearch x\n",
                      "/etc/subuid": "ubuntu:100000:65536\nwellforge:%d:65536\n" % SLO}
        self.owners = owners if owners is not None else SR
        self.write_error = write_error
        if subuid is not None:
            self.files["/etc/subuid"] = subuid
        if upstream is not None:
            self.files["/run/systemd/resolve/resolv.conf"] = upstream
        self.raise_on, self.run_raises, self.count = raise_on, run_raises, count
        self.node_active, self.probe, self.probe_count = node_active, probe or {}, probe_count
        self.proto, self.resolvectl_rc, self.dropin_error, self.stop_rc = proto, resolvectl_rc, dropin_error, stop_rc
        self.enabled, self.show_rc, self.states = enabled, show_rc, states
        self.remove_raises = remove_raises
        um = "user@%d.service" % UID
        self.props = {("Requires", um): user_requires if user_requires is not None else "basic.target %s\n" % EG.GUARD_UNIT,
                      ("Requires", EG.NODE_UNIT): node_requires if node_requires is not None else
                      "sysinit.target %s %s\n" % (EG.GUARD_UNIT, um),
                      ("Before", EG.GUARD_UNIT): "%s %s\n" % (um, EG.NODE_UNIT),
                      ("After", EG.NODE_UNIT): "network.target %s %s\n" % (EG.GUARD_UNIT, um),
                      ("PartOf", EG.runtime_dir_unit(UID)): "%s\n" % EG.GUARD_UNIT}
        for u in (EG.GUARD_UNIT, um, EG.NODE_UNIT, EG.runtime_dir_unit(UID)):
            self.props[("NeedDaemonReload", u)] = "no\n"
        self.props.update(props or {})
        self.stop_raises = stop_raises
        self.marker, self.marker_error, self.cleared, self.idproc = marker, marker_error, 0, idproc

    wall = staticmethod(lambda: NOW)

    # the durable fail-closed marker (§7.60): its effects are recorded in cmds, so their order against the stops is checkable
    def marker_present(self):
        return self.marker is not None

    def write_marker(self, rec):
        self.cmds.append((["<write_marker>"], None))
        if self.marker_error:
            raise self.marker_error
        self.marker = rec

    def identity_processes(self, uid):
        if isinstance(self.idproc, Exception):
            raise self.idproc
        return self.idproc

    def clear_marker(self):
        self.cmds.append((["<clear_marker>"], None))
        self.cleared += 1
        self.marker = None

    def run(self, argv, data=None):
        self.cmds.append((argv, data))
        if self.run_raises and argv[0] == EG.NFT:
            raise FileNotFoundError(argv[0])
        if argv[:2] == [EG.NFT, "-f"]:
            return self.nft_load, "", "err" if self.nft_load else ""
        if argv[:2] == [EG.NFT, "-j"]:
            return self.nft_list, json.dumps(self.lst if self.lst is not None else listing(counts=self.counts)), ""
        if argv[0] == EG.RESOLVECTL:
            return self.resolvectl_rc, self.proto, ""
        if argv[:2] == [EG.SYSTEMCTL, "stop"]:
            if self.stop_raises and self.stop_raises > 0:
                self.stop_raises -= 1
                raise OSError(5, "stop")
            return self.stop_rc, "", ""
        if argv[:3] == [EG.SYSTEMCTL, "is-enabled", EG.GUARD_UNIT]:
            return (0 if self.enabled.strip() == "enabled" else 1), self.enabled, ""
        if argv[:3] == [EG.SYSTEMCTL, "show", "-p"] and argv[4] == "--value":
            return self.show_rc, self.props.get((argv[3], argv[5]), ""), ""
        return 0, "", ""

    def _bump(self, chain, rule):
        if self.count:
            self.counts[chain][rule] += 1

    def read(self, path):
        if path == self.raise_on:
            raise KeyError(path)                   # not an OSError: an unexpected failure inside verify
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def send(self, fam, addr, port):
        name, rule = {a: (n, r) for n, _f, a, r in EG.CANARY_TARGETS}[addr]
        word = self.canary[name]
        if word == "eperm":
            self._bump("canary", rule)
        return word

    def dns(self, addr, port, **kw):
        if self.canary["resolver"] == "answered":
            self._bump("canary", "accept_resolver")
        return self.canary["resolver"]

    def connect(self, fam, addr, port, **kw):
        if self.canary["resolver_tcp"] in ("eperm", "timeout"):
            self._bump("canary", "drop_local")
        return self.canary["resolver_tcp"]

    def probe_as(self, uid):
        self.probed.append(uid)
        word = self.probe.get(str(uid), "eperm")
        if word == "eperm" and self.probe_count:
            self.counts["service_identity"]["drop_v4"] += 1
        return word

    def unit_state(self, unit):
        if self.states and unit in self.states:
            return self.states[unit]
        return "active" if self.node_active and unit == EG.NODE_UNIT else "inactive"

    def ensure_resolved_dropin(self):
        if self.dropin_error:
            raise self.dropin_error
        self.dropins += 1
        return False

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
        if self.remove_raises:
            raise PermissionError("status")


STOPS = [[EG.SYSTEMCTL, "stop", "--no-block", "--job-mode=replace-irreversibly", "wellforge-egress-guard-check.timer",
          "wellforge-node.service", "user@401.service", "wellforge-egress-guard.service"]]
UNIT_STOPS = [[EG.SYSTEMCTL, "stop", "--no-block", "--job-mode=replace-irreversibly", u] for u in STOPS[0][4:]]


def stops(h):
    return [a for a, _d in h.cmds if a[:2] == [EG.SYSTEMCTL, "stop"]]


def reloaded_before_stops(h):
    """fail_closed re-loads the ruleset (`nft -f -`, the rendered one) before its first stop (security re-review L2)."""
    idx = [i for i, (a, _d) in enumerate(h.cmds) if a[:2] == [EG.SYSTEMCTL, "stop"]]
    loads = [i for i, (a, d) in enumerate(h.cmds) if a[:2] == [EG.NFT, "-f"] and d == rs.encode()]
    return bool(idx) and any(i < idx[0] for i in loads)


log = []
h = Host()
C.true("apply: writes the resolved drop-in, loads the rendered ruleset through `nft -f -`, verifies, writes the status",
       EG.apply(h, UID, lambda *a: log.append(a)) and h.dropins == 1 and h.cmds[0] == ([EG.NFT, "-f", "-"], rs.encode())
       and len(h.writes) == 1 and h.writes[0]["policy_digest"] == EG.policy_digest(UID) and stops(h) == [])
C.check("the status records the canary words, the uid probe and only the NUMBER of upstreams (no address, no search domain)",
        (h.writes[0]["canary"], h.writes[0]["uid_probe"], h.writes[0]["resolver_upstream_count"],
         "192.168.5.3" in json.dumps(h.writes[0]), "search" in json.dumps(h.writes[0])),
        (OK, UP, 1, False, False))
C.check("apply probes as the service uid and both ends of its subordinate range, the node stopped", h.probed, [UID, SLO, SHI])
h = Host(node_active=True)
C.true("apply with the node running records the uid probe as skipped (A20: no service-identity process beside it)",
       EG.apply(h, UID, lambda *a: None) and h.probed == [] and h.writes[0]["uid_probe"] == {"skipped": "node_active"})
for desc, kw in (("a uid of the range not refused", {"probe": {str(SHI): "sent"}}),
                 ("the service uid's probe timing out", {"probe": {str(UID): "timeout"}}),
                 ("uid refusals the service chain did not count", {"probe_count": False})):
    h = Host(**kw)
    C.true("apply fails on %s (no status, the unit fails)" % desc,
           not EG.apply(h, UID, lambda *a: None) and h.writes == [] and h.removed >= 1)
h = Host()
EG.check(h, UID, lambda *a: None)
C.true("check (the timer) never forks a service-identity probe", h.probed == [] and h.writes[0]["uid_probe"] is None)
h = Host(dropin_error=PermissionError(13, "x"))
C.true("apply: the resolved drop-in not writable refuses before any load",
       not EG.apply(h, UID, lambda *a: None) and h.cmds == [] and h.removed == 1)
h = Host(nft_load=1)
C.true("apply: an nft load failure writes nothing, removes any status, never verifies",
       not EG.apply(h, UID, lambda *a: None) and h.writes == [] and h.removed == 1 and len(h.cmds) == 1)
h = Host(canary=dict(OK, v4="sent"))
C.true("apply: a canary that is not refused fails the unit, removes the status (the unit failing stops its dependents)",
       not EG.apply(h, UID, lambda *a: None) and h.writes == [] and h.removed >= 1 and stops(h) == [])
h = Host()
C.true("check: an intact guard refreshes the status", EG.check(h, UID, lambda *a: None) and len(h.writes) == 1)
for desc, kw in (("the table gone (nft rc 1)", {"nft_list": 1}),
                 ("the skuid jump removed", {"lst": mutate(lambda l_: l_["nftables"].pop(7))}),
                 ("the canary reaching out", {"canary": dict(OK, mapped="sent")}),
                 ("refusals no guard rule counted (another firewall, not the guard)", {"count": False}),
                 ("the resolver exception unreachable", {"canary": dict(OK, resolver="eperm")}),
                 ("resolv.conf naming the hypervisor resolver", {"resolv": "nameserver 192.168.5.3\n"}),
                 ("the stub listener taken by another process", {"owners": [("dnsmasq", RU)]}),
                 ("the status directory gone (the guard unit was stopped)", {"write_error": NodeError("install_unsafe", "x")}),
                 ("TCP to the resolver reachable (no TCP exception may exist)", {"canary": dict(OK, resolver_tcp="connected")}),
                 ("LLMNR on in systemd-resolved (security re-review L1)",
                  {"proto": PROTO.replace("+DefaultRoute -LLMNR", "+DefaultRoute +LLMNR")}),
                 ("resolvectl failing", {"resolvectl_rc": 1}),
                 ("the guard unit disabled (its RequiredBy symlink gone, security re-review M1)", {"enabled": "disabled\n"}),
                 ("is-enabled giving no answer", {"enabled": ""}),
                 ("the user manager no longer requiring the guard", {"user_requires": "basic.target\n"}),
                 ("the node service no longer requiring the guard", {"node_requires": "sysinit.target\n"}),
                 ("a near-miss unit name in Requires", {"user_requires": "wellforge-egress-guard.service.bak\n"}),
                 ("systemctl show failing", {"show_rc": 1}),
                 ("the guard no longer ordered before the user manager (re-check MEDIUM-1)",
                  {"props": {("Before", EG.GUARD_UNIT): EG.NODE_UNIT + "\n"}}),
                 ("the node no longer ordered after the guard", {"props": {("After", EG.NODE_UNIT): "network.target\n"}}),
                 ("the runtime directory no longer part of the guard (§7.64)",
                  {"props": {("PartOf", EG.runtime_dir_unit(UID)): "\n"}}),
                 ("the node no longer requiring the user manager (§7.64)", {"node_requires": "sysinit.target %s\n" % EG.GUARD_UNIT}),
                 ("a second subordinate range of the account outside the guarded one (review M1)",
                  {"subuid": "wellforge:%d:65536\nwellforge:2000000:65536\n" % SLO}),
                 ("a subordinate range by uid beyond the guarded one", {"subuid": "401:%d:70000\n" % SLO}),
                 ("no upstream server for the stub (review L5)", {"upstream": ""}),
                 ("the verification raising unexpectedly (review M3)", {"raise_on": "/proc/net/route"})):
    h = Host(**kw)
    lines = []
    ok = EG.check(h, UID, lambda *a: lines.append(a))
    C.true("check fails closed on %s: re-checked once, the ruleset re-loaded, status removed, the node, the user manager "
           "and the guard stopped, refusal logged" % desc,
           not ok and h.removed >= 1 and stops(h) == STOPS and h.writes == []
           and h.slept == ([] if "write_error" in kw else [EG.CHECK_RETRY_S])
           and reloaded_before_stops(h) and any(o == "refused" for _k, o, _d in lines))
for desc, st in (("the user manager active (containers may run)", {"user@%d.service" % UID: "active"}),
                 ("the node activating", {EG.NODE_UNIT: "activating"}),
                 ("is-active giving no word", {EG.NODE_UNIT: ""}),
                 ("the user manager deactivating", {"user@%d.service" % UID: "deactivating"})):
    h = Host(states=st)
    _pr, ev = EG.verify(h, UID, probe_uids=True)
    C.true("uid probe skipped (fail-safe, re-review L1) on %s: no probe sent" % desc,
           ev["uid_probe"] == {"skipped": "node_active"} and h.probed == [])
h = Host(states={EG.NODE_UNIT: "failed", "user@%d.service" % UID: "inactive"})
_pr, ev = EG.verify(h, UID, probe_uids=True)
C.true("uid probe runs when both are plainly down (failed / inactive)", len(h.probed) == 3)
h = Host(nft_list=1, remove_raises=True)
EG.check(h, UID, lambda *a: None)
C.check("fail_closed: a failing status removal never skips the stops (re-review L2)", stops(h), STOPS)

# a pending daemon-reload (security re-check NEW-1): strict at apply, observed (never a stop) on a tick
for unit in (EG.GUARD_UNIT, "user@%d.service" % UID, EG.NODE_UNIT):
    h = Host(props={("NeedDaemonReload", unit): "yes\n"})
    lines = []
    C.true("tick: %s needing a daemon-reload (an upgrade between the unit write and its reload) is observed, not a "
           "stop: the status refreshed" % unit,
           EG.check(h, UID, lambda *a: lines.append(a)) and stops(h) == [] and len(h.writes) == 1
           and any(o == "observed" and EG.PENDING_RELOAD in d for _k, o, d in lines))
    h = Host(props={("NeedDaemonReload", unit): "yes\n"}, states={EG.NODE_UNIT: "inactive"})
    C.true("apply: %s needing a daemon-reload refuses (every boot loads the on-disk config, so this is strict)" % unit,
           EG.apply(h, UID, lambda *a: None) is False and h.writes == [])
h = Host(props={("NeedDaemonReload", EG.NODE_UNIT): ""})
C.true("tick: NeedDaemonReload not answered is still a failure (unread is not pending)",
       EG.check(h, UID, lambda *a: None) is False and stops(h) == STOPS)
h = Host(props={("NeedDaemonReload", EG.NODE_UNIT): "yes\n", ("Before", EG.GUARD_UNIT): EG.NODE_UNIT + "\n"})
C.true("tick: a pending reload does not excuse a lost ordering (that still fails closed)",
       EG.check(h, UID, lambda *a: None) is False and stops(h) == STOPS)

h = Host(nft_list=1, stop_raises=1)
EG.check(h, UID, lambda *a: None)
C.true("fail_closed: the one stop request raising is retried unit by unit, the guard last (QE re-check 1, §7.60)",
       [a for a, _d in h.cmds if a[:2] == [EG.SYSTEMCTL, "stop"]] == STOPS + UNIT_STOPS)


def _raising_log(*_a):
    raise BrokenPipeError(32, "journal")


h = Host(nft_list=1)
C.true("check: a logger that raises (a broken journal pipe) never skips the fail-closed stops (re-check LOW-1)",
       EG.check(h, UID, _raising_log) is False and stops(h) == STOPS and h.removed >= 1)
h = Host(nft_list=1, stop_rc=5)
lines = []
EG.check(h, UID, lambda *a: lines.append(a))
C.true("fail_closed logs a refused stop (rc) instead of ignoring it", any("rc 5" in str(d) for _k, _o, d in lines))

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
       not EG.apply(h, UID, lambda *a: None) and h.writes == []
       and h.slept == [EG.APPLY_RETRY_S] * (EG.APPLY_ATTEMPTS - 1) + [EG.CHECK_RETRY_S]
       and EG.APPLY_ATTEMPTS * EG.APPLY_RETRY_S <= 60)
h = Booting(2)
C.true("check: one passing hiccup (a failed verification, then a good one) is not a loss: no stop, the status refreshed",
       EG.check(h, UID, lambda *a: None) and len(h.writes) == 1 and stops(h) == [] and h.slept == [EG.CHECK_RETRY_S])

# the resolved drop-in writer (re-review L4; QE re-check 3), against a temporary directory
import tempfile  # noqa: E402
_dd = tempfile.mkdtemp(prefix="wf-dropin-")
_dp = os.path.join(_dd, "resolved.conf.d", "90-wellforge-egress-guard.conf")


def _runner(proto):
    calls = []

    def run(argv, data=None):
        calls.append(argv)
        return (0, proto, "") if argv[0] == EG.RESOLVECTL else (0, "", "")
    return run, calls


def _restarts(calls):
    return [a for a in calls if a == [EG.SYSTEMCTL, "restart", "systemd-resolved.service"]]


r, calls = _runner(PROTO)
C.true("drop-in: a missing file is written (exact text, 0644), resolved restarted once",
       EG.RealHost.ensure_resolved_dropin(_dp, r) is True and open(_dp).read() == EG.RESOLVED_DROPIN_TEXT
       and (os.stat(_dp).st_mode & 0o777) == 0o644 and len(_restarts(calls)) == 1 and not os.path.exists(_dp + ".tmp"))
r, calls = _runner(PROTO)
C.true("drop-in: unchanged and resolved reports LLMNR/mDNS off -> nothing done, no restart",
       EG.RealHost.ensure_resolved_dropin(_dp, r) is False and _restarts(calls) == [])
r, calls = _runner(PROTO.replace("-LLMNR", "+LLMNR"))
C.true("drop-in: unchanged but resolved still reports LLMNR on -> restarted",
       EG.RealHost.ensure_resolved_dropin(_dp, r) is True and len(_restarts(calls)) == 1)
with open(_dp, "wb") as f:
    f.write(b"\xff\xfe not utf-8")
r, calls = _runner(PROTO)
C.true("drop-in: an undecodable file is rewritten, not a crash (re-check LOW-2)",
       EG.RealHost.ensure_resolved_dropin(_dp, r) is True and open(_dp).read() == EG.RESOLVED_DROPIN_TEXT)
_victim = os.path.join(_dd, "victim")
with open(_victim, "w") as f:
    f.write("keep")
os.unlink(_dp)
os.symlink(_victim, _dp)
r, calls = _runner(PROTO)
C.true("drop-in: a symlink planted as the drop-in is replaced by a regular file; its target is untouched",
       EG.RealHost.ensure_resolved_dropin(_dp, r) is True and not os.path.islink(_dp)
       and open(_dp).read() == EG.RESOLVED_DROPIN_TEXT and open(_victim).read() == "keep")
_twin = os.path.join(_dd, "twin")
with open(_twin, "w") as f:
    f.write(EG.RESOLVED_DROPIN_TEXT)            # a link to a file with the exact text: still not trusted (O_NOFOLLOW)
os.unlink(_dp)
os.symlink(_twin, _dp)
r, calls = _runner(PROTO)
C.true("drop-in: a symlink to a file holding the exact text is still replaced by a regular file",
       EG.RealHost.ensure_resolved_dropin(_dp, r) is True and not os.path.islink(_dp))
os.unlink(_dp)
os.symlink(_victim, _dp + ".tmp")
r, calls = _runner(PROTO)
C.true("drop-in: a symlink planted as the .tmp file is removed, never written through",
       EG.RealHost.ensure_resolved_dropin(_dp, r) is True and open(_victim).read() == "keep"
       and not os.path.lexists(_dp + ".tmp") and open(_dp).read() == EG.RESOLVED_DROPIN_TEXT)
shutil.rmtree(_dd)

# the CLI refuses outside Linux and without root
from forgenode import cli as CLI  # noqa: E402
from forgenode.layout import Layout  # noqa: E402
cfg = T.sample_config("linux")
C.raises("cli: egress-guard is refused for a non-root caller", "not_root",
         lambda: CLI._egress_guard(Layout("linux"), cfg, "check", host=Host(), euid=1000))
C.raises("cli: egress-guard is refused on macOS", "unsupported_platform",
         lambda: CLI._egress_guard(Layout("darwin"), cfg, "check", host=Host(), euid=0))

# producer -> judge (QE re-review S-1): the CLI's real stderr lines at apply, fed to the G1 resolver judge's own parser
import contextlib  # noqa: E402
import importlib.util  # noqa: E402
import io  # noqa: E402
_NETP = os.path.join(HERE, "..", "..", "..", "scripts", "tests", "wf008c-g1-net.py")
if os.path.exists(_NETP):
    _spec = importlib.util.spec_from_file_location("wf008c_g1_net", _NETP)
    NETJ = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(NETJ)
    pcfg = copy.deepcopy(cfg)
    pcfg["service"]["uid"] = UID
    err_, out_ = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err_), contextlib.redirect_stdout(out_):
        rc_ = CLI._egress_guard(Layout("linux"), pcfg, "apply", host=Host(), euid=0)
    C.check("producer -> judge: the CLI's apply stderr carries the uid probe the G1 judge reads, as eperm for the uid and "
            "both subordinate ends", (rc_, NETJ.last_uid_probe(err_.getvalue())),
            (CLI.EXIT_OK, {str(UID): "eperm", str(SLO): "eperm", str(SHI): "eperm"}))
    err_ = io.StringIO()
    with contextlib.redirect_stderr(err_), contextlib.redirect_stdout(io.StringIO()):
        CLI._egress_guard(Layout("linux"), pcfg, "apply", host=Host(node_active=True), euid=0)
    C.check("producer -> judge: apply beside a running node logs a skipped probe, which the judge sees as such",
            NETJ.last_uid_probe(err_.getvalue()), {"skipped": "node_active"})
else:
    print("  producer -> judge: SKIPPED: the G1 driver is not in this checkout")

# ── Lima defence in depth (the macOS node's template) ────────────────────────────────────────────────────────────
TPL = os.path.join(HERE, "..", "..", "config", "node", "lima", "wellforge-node.yaml")
with open(TPL, encoding="utf-8") as f:
    tpl = [ln for ln in f.read().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
C.true("Lima template: networkOpts.hostLoopback is false (defence in depth beside the guard)",
       "networkOpts:" in tpl and tpl[tpl.index("networkOpts:") + 1] == "  hostLoopback: false")
C.true("Lima template: requires Lima >= 2.3.0 (hostLoopback's first release), still the vz backend",
       "minimumLimaVersion: 2.3.0" in tpl and "vmType: vz" in tpl)

# ── durable fail-closed (§7.60) ───────────────────────────────────────────────────────────────────────────────────
def kinds(h):
    """The order of the effects that matter: marker, ruleset load, stop request, clear, start/restart."""
    out = []
    for a, d in h.cmds:
        if a[0].startswith("<"):
            out.append(a[0].strip("<>"))
        elif a[:2] == [EG.NFT, "-f"]:
            out.append("load")
        elif a[:2] == [EG.SYSTEMCTL, "stop"]:
            out.append("stop")
        elif a[:2] in ([EG.SYSTEMCTL, "restart"], [EG.SYSTEMCTL, "start"]):
            out.append(a[1])
    return out


C.check("stop_argv: one systemctl call, irreversible jobs (a later check start cannot cancel them), the timer first and "
        "the guard last (its stop kills this check)", EG.stop_argv(UID), STOPS[0])
h = Host(nft_list=1)
lines = []
EG.check(h, UID, lambda *a: lines.append(a))
C.check("a loss: the marker is written BEFORE the ruleset re-load and the one stop request (§7.60)",
        kinds(h)[:3], ["write_marker", "load", "stop"])
C.true("the marker carries the uid, a reason word and the time, never an address",
       h.marker == {"schema": EG.MARKER_SCHEMA, "uid": UID, "reason": "verification_failed", "failed_at": NOW})
h = Host(nft_list=1, marker={"schema": 1, "uid": UID, "reason": "verification_failed", "failed_at": 1.0})
EG.check(h, UID, lambda *a: None)
C.true("an existing marker is kept (its first failure time), never rewritten", h.marker["failed_at"] == 1.0
       and "write_marker" not in kinds(h))
h = Host(nft_list=1, marker_error=OSError(28, "nospc"))
lines = []
EG.check(h, UID, lambda *a: lines.append(a))
C.true("the marker failing to be written never skips the re-load and the stops (logged)",
       stops(h) == STOPS and any("marker could not be written" in str(d) for _k, _o, d in lines))

# the §7.59 failure, replayed: the check failed closed, its stops were lost (the guard stayed active), and the next tick
# finds the table re-loaded and healthy. Before §7.60 that tick re-armed (wrote the status); now it re-issues the stops.
h = Host()
C.true("negative control: a healthy host without a marker passes a tick and writes the status",
       EG.check(h, UID, lambda *a: None) and len(h.writes) == 1)
h = Host(marker={"schema": 1, "uid": UID, "reason": "verification_failed", "failed_at": NOW - 10})
lines = []
ok = EG.check(h, UID, lambda *a: lines.append(a))
C.true("interrupted shutdown: a tick on a healthy host WITH the marker never re-arms (no status written, the status "
       "removed), re-issues the irreversible stops, and logs the remedy", not ok and h.writes == [] and h.removed >= 1
       and stops(h) == STOPS and any("egress-guard recover" in str(d) for _k, _o, d in lines))
C.true("... and does not even verify (no nft listing, no canary): nothing a check finds can clear the marker",
       not any(a[:2] == [EG.NFT, "-j"] for a, _d in h.cmds))
h = Host(marker={"schema": 1})
C.true("check without stop_on_failure (apply's own) with a marker: the status removed, no stop",
       EG.check(h, UID, lambda *a: None, stop_on_failure=False) is False and h.writes == [] and stops(h) == [])


class Racing(Host):
    """A marker written by another check between this one's verification and its status write."""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.asked = 0

    def marker_present(self):
        self.asked += 1
        return self.asked > 1


h = Racing()
C.true("a marker appearing after the verification: the status just written is removed again, the tick fails",
       EG.check(h, UID, lambda *a: None) is False and h.removed >= 1)


class Unknown(Host):
    def marker_present(self):
        raise PermissionError(13, "marker")


h = Unknown()
C.true("a marker that cannot be checked counts as present (fail-safe): no status written",
       EG.check(h, UID, lambda *a: None) is False and h.writes == [])

# reboot / guard restart: apply runs again (ExecStart) on a node whose marker survived (/var/lib)
h = Host(states={EG.NODE_UNIT: "inactive"}, marker={"schema": 1})
lines = []
C.true("apply with the marker (a reboot or a guard restart) refuses: no status, the ruleset still loaded, no probe, the "
       "remedy logged", EG.apply(h, UID, lambda *a: lines.append(a)) is False and h.writes == [] and h.probed == []
       and kinds(h) == ["load"] and h.removed >= 1 and any("egress-guard recover" in str(d) for _k, _o, d in lines))
C.true("... refused before anything else: no resolver drop-in written, no verification (no nft listing, no retry sleep)",
       h.dropins == 0 and h.slept == [] and not any(a[:2] == [EG.NFT, "-j"] for a, _d in h.cmds))
h = Host(states={EG.NODE_UNIT: "inactive"})
C.true("negative control: apply without the marker arms the guard (status written)",
       EG.apply(h, UID, lambda *a: None) and len(h.writes) == 1)
# repeated restarts: each apply and each tick refuses again while the marker stays
h = Host(states={EG.NODE_UNIT: "inactive"}, marker={"schema": 1})
C.true("repeated restarts and ticks with the marker: never a status, the marker never cleared",
       not any(EG.apply(h, UID, lambda *a: None) or EG.check(h, UID, lambda *a: None) for _ in range(3))
       and h.writes == [] and h.cleared == 0 and h.marker == {"schema": 1})

# read_status: the node and doctor see the marker first
C.check("read_status: the marker present -> failed_closed, whatever a status says (no workload while it exists)",
        EG.read_status(NOW, UID, reader=lambda p: raw, marker=lambda: True), "failed_closed")
C.check("negative control: the same status without the marker -> proceed",
        EG.read_status(NOW + 3, UID, reader=lambda p: raw, marker=lambda: False), None)
tmp = T.tmpdir("wf-egmark") if hasattr(T, "tmpdir") else __import__("tempfile").mkdtemp(prefix="wf-egmark-")
mp = os.path.join(tmp, EG.MARKER_NAME)
C.true("marker_present: no such file -> absent", EG.marker_present(mp) is False)
os.symlink("/nonexistent", mp)
C.true("marker_present: a dangling link at the marker path -> present (fail-safe)", EG.marker_present(mp))
os.unlink(mp)


def _eacces(_p):
    raise PermissionError(13, "denied")


C.true("marker_present: an unreadable directory -> present (fail-safe)", EG.marker_present(mp, lstat=_eacces))
with open(mp, "w") as f:
    f.write("{}")
C.true("marker_present: a file -> present", EG.marker_present(mp))
shutil.rmtree(tmp)
if os.geteuid() != 0:
    saved = EG.MARKER_DIR
    EG.MARKER_DIR = __import__("tempfile").mkdtemp(prefix="wf-egmark-")
    try:
        EG.RealHost.write_marker({"schema": 1})
        C.true("RealHost.write_marker refuses a marker directory not owned by root", False)
    except NodeError as e:
        C.check("RealHost.write_marker refuses a marker directory not owned by root (negative control)", e.code,
                "install_unsafe")
    finally:
        shutil.rmtree(EG.MARKER_DIR)
        EG.MARKER_DIR = saved

# recover: the only way out
M = {"schema": 1, "uid": UID, "reason": "verification_failed", "failed_at": NOW - 60}
ACT = {EG.GUARD_UNIT: "active", EG.CHECK_TIMER: "active", EG.NODE_UNIT: "active"}
h = Host(states=ACT)
C.true("recover without a marker on a running guard and node: success, nothing done (no load, no start)",
       EG.recover(h, UID, lambda *a: None) and kinds(h) == [])
h = Host()
C.true("recover without a marker on a stopped guard: refused (never a false ok), nothing done",
       EG.recover(h, UID, lambda *a: None) is False and kinds(h) == [])
for desc, kw in (("the node active", {"states": {EG.NODE_UNIT: "active"}}),
                 ("the check running", {"states": {EG.CHECK_UNIT: "activating"}}),
                 ("the check timer active", {"states": {EG.CHECK_TIMER: "active"}}),
                 ("a unit state without an answer", {"states": {EG.CHECK_UNIT: ""}}),
                 ("two processes of the service identity left (a stray container, a login session)", {"idproc": 2}),
                 ("the identity processes not countable", {"idproc": OSError(5, "proc")})):
    h = Host(marker=dict(M), **kw)
    C.true("recover refuses BEFORE any load or verification with %s (the verification alone would pass)" % desc,
           EG.recover(h, UID, lambda *a: None) is False and kinds(h) == [] and h.marker == M)
for desc, kw in (("the node active", {"states": {EG.NODE_UNIT: "active"}}),
                 ("the user manager deactivating (its stop still running)",
                  {"states": {"user@%d.service" % UID: "deactivating"}}),
                 ("the ruleset not loading", {"nft_load": 1}),
                 ("the verification failing (the table cannot be listed)", {"nft_list": 1}),
                 ("the resolver not verified", {"owners": []}),
                 ("the wiring pending a daemon-reload (strict)", {"props": {("NeedDaemonReload", EG.NODE_UNIT): "yes\n"}}),
                 ("the uid probe passing a packet", {"probe": {str(UID): "sent"}})):
    h = Host(marker=dict(M), **kw)
    lines = []
    C.true("recover refuses with %s: the marker kept, nothing started" % desc,
           EG.recover(h, UID, lambda *a: lines.append(a)) is False and h.marker == M and h.cleared == 0
           and not any(k in ("restart", "start") for k in kinds(h)) and any(o == "refused" for _k, o, _d in lines))


class ClearFails(Host):
    def clear_marker(self):
        raise OSError(30, "rofs")


h = ClearFails(marker=dict(M))
C.true("recover: the marker failing to clear -> refused, nothing started",
       EG.recover(h, UID, lambda *a: None) is False and not any(k in ("restart", "start") for k in kinds(h)))
h = Host(marker=dict(M))
lines = []
ok = EG.recover(h, UID, lambda *a: lines.append(a))
C.check("recover: load, full verification (uid probe sent), THEN the marker cleared, the guard restarted, the timer and "
        "the node started", (ok, kinds(h), len(h.probed)), (True, ["load", "clear_marker", "restart", "start"], 3))
C.true("recover: the starts are exactly the guard restart, then the timer and the node",
       [a for a, _d in h.cmds if a[:2] in ([EG.SYSTEMCTL, "restart"], [EG.SYSTEMCTL, "start"])]
       == [[EG.SYSTEMCTL, "restart", EG.GUARD_UNIT], [EG.SYSTEMCTL, "start", EG.CHECK_TIMER, EG.NODE_UNIT]])
C.true("after recover a tick arms again (negative control of the marker)", EG.check(h, UID, lambda *a: None)
       and len(h.writes) == 1)


class RestartFails(Host):
    def run(self, argv, data=None):
        if argv[:2] == [EG.SYSTEMCTL, "restart"]:
            self.cmds.append((argv, data))
            return 1, "", ""
        return super().run(argv, data)


h = RestartFails(marker=dict(M))
C.true("recover: the guard restart failing (its apply refused) -> False, the node not started, the marker written again",
       EG.recover(h, UID, lambda *a: None) is False and kinds(h)[-2:] == ["restart", "write_marker"]
       and (h.marker or {}).get("reason") == "recover_failed")
h.cmds.clear()
C.true("... so a second recover verifies everything again (never 'nothing to recover')",
       EG.recover(h, UID, lambda *a: None) is False and kinds(h)[:2] == ["load", "clear_marker"] and len(h.probed) == 6)
C.true("the stop-timeout drop-in is for user@<uid>.service alone, never the user@ template (§7.60)",
       EG.user_stop_dropin(UID) == "/etc/systemd/system/user@%d.service.d/zz-wellforge-stop-timeout.conf" % UID
       and "TimeoutStopSec=30s" in EG.USER_STOP_DROPIN_TEXT)
C.true("the drop-in's name sorts after the distribution's user@.service.d drop-ins (systemd parses them in filename order; "
       "Ubuntu's timeout.conf sets 5 s), and the former 50- name would not (negative control)",
       sorted(["10-login-barrier.conf", "timeout.conf", "delegate.conf", EG.USER_STOP_DROPIN_NAME])[-1]
       == EG.USER_STOP_DROPIN_NAME and sorted(["timeout.conf", "50-wellforge-stop-timeout.conf"])[-1] == "timeout.conf")


# §7.60 regression: a module-level helper named like an existing one replaced it (the marker check shadowed the socket
# helper `_marked(family, proto)`), so every REAL canary probe raised TypeError and the installed guard failed closed. The
# fakes above never call the real probes; this runs the real send/connect/dns chain on sockets that cannot be marked
# (no packet leaves: setsockopt is refused), and each must return its word, never raise.
class _NoMarkSocket:
    def __init__(self, *a, **kw):
        pass

    def setsockopt(self, *a):
        raise PermissionError(1, "Operation not permitted")

    def close(self):
        pass


_real_socket = EG.socket.socket
EG.socket.socket = _NoMarkSocket
try:
    try:
        _words = EG.run_canary(EG.marked_send, EG.marked_dns, EG.marked_connect)
        _err = None
    except Exception as e:                       # noqa: BLE001
        _words, _err = None, type(e).__name__
finally:
    EG.socket.socket = _real_socket
C.true("real probes: run_canary through the real marked_send/marked_dns/marked_connect returns a word per probe (eperm), "
       "never an exception (%s)" % _err,
       _err is None and isinstance(_words, dict) and set(_words.values()) <= {"eperm"})
import ast as _ast  # noqa: E402
_FN = os.path.join(os.path.dirname(os.path.abspath(EG.__file__)))


def _dup_toplevel(src):
    seen, dup = set(), []
    for node in _ast.parse(src).body:
        if isinstance(node, (_ast.FunctionDef, _ast.ClassDef)):
            if node.name in seen:
                dup.append(node.name)
            seen.add(node.name)
    return dup


_dups = {f: _dup_toplevel(open(os.path.join(_FN, f), encoding="utf-8").read())
         for f in sorted(os.listdir(_FN)) if f.endswith(".py")}
C.check("no forgenode module defines the same top-level function or class twice (a later one silently replaces the first)",
        {f: d for f, d in _dups.items() if d}, {})
C.check("negative control: a duplicated top-level def is reported", _dup_toplevel("def a(x):\n    pass\ndef a(y):\n    pass\n"),
        ["a"])


# the node service refuses a failed-closed guard at once (not a late tick: no 6 s re-read)
import types as _ty  # noqa: E402
from forgenode import service as SVC  # noqa: E402
_waits, _lines, _refused = [], [], None
try:
    SVC._check_egress_guard(_ty.SimpleNamespace(egress_guard=lambda u: "failed_closed"), {"service": {"uid": UID}},
                            _ty.SimpleNamespace(line=lambda *a: _lines.append(a)),
                            _ty.SimpleNamespace(wait=lambda t: _waits.append(t)))
except Exception as e:                           # noqa: BLE001
    _refused = type(e).__name__
C.true("node: failed_closed is refused at once as egress_guard_unverified, without the 6 s re-read",
       _waits == [] and _refused is not None
       and any("egress_guard_unverified" in str(a) and "failed_closed" in str(a) for a in _lines))
# the CLI: `forge-node egress-guard recover` dispatches to recover (root, Linux only)
import io as _io  # noqa: E402
import types as _types  # noqa: E402
from forgenode import cli as CLI  # noqa: E402
_buf, _err, _so, _se = _io.StringIO(), _io.StringIO(), sys.stdout, sys.stderr
h = Host(marker=dict(M))
sys.stdout, sys.stderr = _buf, _err
try:
    rc = CLI._egress_guard(_types.SimpleNamespace(platform="linux"), {"service": {"uid": UID}}, "recover", host=h, euid=0)
finally:
    sys.stdout, sys.stderr = _so, _se
C.true("cli: egress-guard recover runs recover (marker cleared, exit 0, verdict on stdout)",
       rc == 0 and h.marker is None and '"egress_guard": "recover"' in _buf.getvalue())
C.raises("cli: egress-guard recover refuses a non-root caller", "not_root",
         lambda: CLI._egress_guard(_types.SimpleNamespace(platform="linux"), {"service": {"uid": UID}}, "recover",
                                   host=Host(marker=dict(M)), euid=1000))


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
    had_dropin = os.path.exists(EG.RESOLVED_DROPIN)
    try:
        rc, _o, err = host.run([EG.NFT, "-f", "-"], EG.ruleset(TUID).encode())
        C.check("real: the rendered ruleset loads (%s)" % err.strip()[:200], rc, 0)
        rc, out, _e = host.run([EG.NFT, "-j", "list", "table", EG.FAMILY, EG.TABLE])
        before = json.loads(out)
        C.check("real: the REAL nft -j listing passes the structure judge", EG.judge_structure(before, TUID), [])
        C.true("real: ... and fails it for another uid", EG.judge_structure(before, TUID + 1) != [])
        C.true("real: the systemd-resolved stub exists (a real verification needs it)",
               os.path.exists("/run/systemd/resolve/stub-resolv.conf"))
        # §7.62: CI saved the runner image's own resolv.conf before making the runner the stub. When that original named
        # anything but the stub alone, the judge must refuse it: the negative control on real data (never recorded here)
        orig = os.environ.get("WF_EGRESS_GUARD_RUNNER_RESOLV")
        if orig and os.path.exists(orig):
            ons = EG.nameservers(open(orig).read())
            if ons != [EG.RESOLVER]:
                C.true("real: the runner image's original resolv.conf (%d nameservers) is refused by the resolver judge"
                       % len(ons), EG.judge_resolver(ons, [("x", 0)], [("x", 0)], 0) != [] and
                       any("not exactly" in x for x in EG.judge_resolver(ons, [], [], None)))
            else:
                print("  real: the runner image's original resolv.conf was already the stub alone (nothing to refuse)")
            C.check("real: /etc/resolv.conf now names exactly the stub",
                    EG.nameservers(open("/etc/resolv.conf").read()), [EG.RESOLVER])
        can = EG.run_canary()
        rc, out, _e = host.run([EG.NFT, "-j", "list", "table", EG.FAMILY, EG.TABLE])
        after = json.loads(out)
        C.check("real: the canaries are refused and each refusal counted by its own rule in the canary chain (%s)" % can,
                EG.judge_canary(can, EG.chain_counters(before, "canary"), EG.chain_counters(after, "canary")), [])
        C.check("real: the service chain counted none of it (QE B1)", EG.chain_counters(after, "service_identity"),
                dict.fromkeys(EG.CANARY_RULES, 0))
        uids = {str(u): EG.probe_as(u) for u in (TUID, TLO, THI)}
        rc, out, _e = host.run([EG.NFT, "-j", "list", "table", EG.FAMILY, EG.TABLE])
        done = json.loads(out)
        C.check("real: UDP as the matched uid and both ends of its subordinate range is refused and counted by the service "
                "chain (%s)" % uids, EG.judge_uid_probe(uids, EG.chain_counters(after, "service_identity"),
                                                         EG.chain_counters(done, "service_identity")), [])
        C.check("real: negative control: the uid just past the subordinate range is not matched (its datagram leaves for "
                "a documentation address)", EG.probe_as(THI + 1), "sent")
        C.check("real: negative control: root (another uid, no mark) is not matched", EG.probe_as(0), "sent")
        v6 = ("import socket,os\nos.setgroups([]); os.setgid(65534); os.setuid(%d)\nout=[]\n"
              "for a in ('::1','::ffff:127.0.0.1','::ffff:10.0.2.2'):\n"
              "  try:\n    s=socket.socket(socket.AF_INET6, socket.SOCK_DGRAM); s.sendto(b'x',(a,9)); out.append('sent')\n"
              "  except PermissionError: out.append('eperm')\n"
              "  except OSError as e: out.append('errno%%d' %% e.errno)\n"
              "print(','.join(out))\n") % TUID
        p = subprocess.run([sys.executable, "-I", "-c", v6], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        got = p.stdout.decode().strip()
        C.true("real: IPv6 loopback and IPv4-mapped targets are refused for the matched uid too (%s)" % got,
               got in ("eperm,eperm,eperm", "errno97,errno97,errno97"))
        tcp = ("import socket,os\nos.setgroups([]); os.setgid(65534); os.setuid(%d)\ns=socket.socket(); s.settimeout(2)\n"
               "try:\n  s.connect(('192.0.2.1',9)); print('connected')\nexcept PermissionError: print('eperm')\n"
               "except socket.timeout: print('timeout')\nexcept OSError as e: print('errno%%d' %% e.errno)\n") % TUID
        p = subprocess.run([sys.executable, "-I", "-c", tcp], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        got = p.stdout.decode().strip()
        print("  OBSERVED real: a dropped TCP connect() of the matched uid reports %r on this kernel (QE re-review B-B)" % got)
        C.true("real: ... and never connects", got in ("eperm", "timeout"))
        host.ensure_resolved_dropin()
        # This host does not install the units, so the boot-wiring problems are expected here (and only those); the
        # installed-node e2e (forgenode-linux-e2e.sh) and G1 judge the wiring with the units in place. systemd-resolved may
        # still be restarting after the drop-in: poll up to 30 s (QE re-review S-5).
        wiring = EG._wiring(host, TUID)
        C.true("real: without installed units the wiring judge reports the guard not enabled (a negative control)",
               any("not enabled" in w for w in wiring))
        for _i in range(30):
            problems, ev = EG.verify(host, TUID, probe_uids=True)
            rest = [p_ for p_ in problems if p_ not in wiring]
            if not rest:
                break
            time.sleep(1)
        C.check("real: the module's full verify passes apart from the uninstalled units' wiring (structure, counted canary, "
                "uid probe, resolver identity, LLMNR/mDNS off, upstream, subuid, gateways): %s"
                % {k: ev.get(k) for k in ("canary", "uid_probe")}, rest, [])
    finally:
        host.run([EG.NFT, "delete", "table", EG.FAMILY, EG.TABLE])
        rc, _o, _e = host.run([EG.NFT, "list", "table", EG.FAMILY, EG.TABLE])
        C.true("real: the table is removed again", rc != 0)
        if not had_dropin and os.path.exists(EG.RESOLVED_DROPIN):
            os.unlink(EG.RESOLVED_DROPIN)
            host.run([EG.SYSTEMCTL, "restart", "systemd-resolved.service"])
C.done()
