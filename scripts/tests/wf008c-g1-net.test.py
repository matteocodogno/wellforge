#!/usr/bin/env python3
"""The round-13 G1 network, loss and crash phases judge what they claim (WF-008C §7.44; TRACEABILITY.md P9-P14, P18, P19,
P21; QE corrections 1, 3, 7, 8, 10; operator decisions 5 and 6): `scripts/tests/wf008c-g1-net.py`, the helper of
`specs/20261211-controlled-egress/g1/g1-phases-b.sh`.

Deterministic and Docker-free. What the phases send through the installed relay is exercised against the SHIPPED relay
(`forgeworker/backends/egress_relay.py`, in process over a local socket with an injected resolver and connector): the
probe's ClientHello is parsed by the relay's own `clienthello_sni`; an AAAA-only name is answered 200, then fails at
connect with zero bytes either way and is logged `failed/connect_failed` (a connection failure, not a policy refusal); a
non-global or mapped answer is 403 `forbidden_address`; a host outside the profile is 403 `host_denied` logged as host
`invalid` (which is why the N1 judge counts host_denied against the self-check's ip_literal). The N6 twin's create body
is derived from a worker configuration built by the product's own `profile_config` and `bootstrap_command`. The 5.7a
second claim runs the product's `forgerun.Store.claim` on a real store: refused under a live lease, every table
unchanged; on a free task it is GRANTED and the judge fails.

NEGATIVE CONTROLS: every judge gets a passing fixture, then one mutation per assertion it guards, each of which must
FAIL (or, for a scenario that was not exercised, RETRY / BLOCKED): a connected direct target, a second interface, a DNS
answer, a refused positive control, an unrefused bypass, an unhardened relay, a binding label that differs, the socket
volume mounted in the worker, a twin with the egress flag or a proxy variable or a default client that reached out; an
exit-slice record with a null exit code, a mid-run record with one, a ledger that is not egress-health, a second execute
attempt, an accepted run, a relay die after the worker's; an operator cancel that is not first, a progress without the
lost role, an ok result; a non-global name that was answered 200, an AAAA-only name that moved a byte, a name whose
public answer does not match its plan (never contacted, BLOCKED); a CONNECT to the provider that passed the host check,
bytes moved for a non-profile host, a probe that was answered 200; a plane container not running, a shared nonce, an
obligation not held, a granted or side-effecting claim, a relay whose hosts grew, an added host that was allowed, an
adopted or removed look-alike, a create after the kill. Pinned: the helper's copies of product constants equal the product's.
Run: python3 scripts/tests/wf008c-g1-net.test.py      (WF_G1_NET=<path> runs it against another copy of the helper)
"""
import copy
import importlib.util
import io
import json
import re
import os
import shutil
import socket
import sys
import tempfile
import threading
import contextlib

import sqlite3  # noqa: E402

# the 5.7a section runs the product's store, which refuses a Python linking SQLite < 3.51.3: re-run under a uv-managed
# 3.13 (what scripts/check-all.sh and CI do for the run-state suites) when this interpreter's SQLite is older
if sqlite3.sqlite_version_info < (3, 51, 3) and not os.environ.get("WF_G1_NET_REEXEC") and shutil.which("uv"):
    os.environ["WF_G1_NET_REEXEC"] = "1"
    os.execvp("uv", ["uv", "run", "--quiet", "--managed-python", "--python", "3.13", "--with", "pyyaml", "python",
                          os.path.abspath(__file__)])
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(ROOT, "wellforge-plugin", "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, os.path.join(SCRIPTS, "tests"))
from forgeworker import credentials as CR  # noqa: E402
from forgeworker import egress as EG  # noqa: E402
from forgeworker.backends import container as K  # noqa: E402
from forgeworker.backends import egress_relay as R  # noqa: E402


def _mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


N = _mod("g1net", os.environ.get("WF_G1_NET") or os.path.join(HERE, "wf008c-g1-net.py"))
BOOT = _mod("wfboot", os.path.join(ROOT, "adapters", "worker-image", "bootstrap.py"))
PASSED, FAILED = [0], [0]
SKIPPED = False


def check(desc, got, want):
    if got == want:
        PASSED[0] += 1
    else:
        FAILED[0] += 1
        print("  FAIL: %s\n        want %r\n        got  %r" % (desc, want, got))


def results(v):
    return [r for r, _t in v]


def verdict(v):
    rs = results(v)
    return "FAIL" if "FAIL" in rs else ("RETRY" if "RETRY" in rs else "PASS")


def fails_with(desc, v, word):
    """The mutation must produce a FAIL whose text names `word` (the assertion it guards)."""
    hit = [t for r, t in v if r == "FAIL" and word.lower() in t.lower()]
    check("negative control: %s -> FAIL naming %r" % (desc, word), bool(hit), True)
    if not hit:
        print("        lines: %s" % [(r, t[:120]) for r, t in v if r != "PASS"])


def clean(desc, v):
    bad = [(r, t[:160]) for r, t in v if r not in ("PASS", "OBSERVED", "INFO")]
    check("positive fixture: %s has no FAIL/RETRY/BLOCKED" % desc, bad, [])


# ═══ pins: the helper's copies of product constants ═══
print("# pins")
check("BOOTSTRAP_PREFIX = credentials.BOOTSTRAP_PREFIX", N.BOOTSTRAP_PREFIX, list(CR.BOOTSTRAP_PREFIX))
check("BOOTSTRAP_ENV = the bootstrap's ENV_ALLOWLIST names", tuple(N.BOOTSTRAP_ENV), tuple(k for k, _v in BOOT.ENV_ALLOWLIST))
check("EGRESS_FLAG is the bootstrap's flag", CR.bootstrap_command(["x"], egress_proxy=True)[4], N.EGRESS_FLAG)
check("TWIN_HOST_KEYS = HOST_CONFIG_KEYS - Binds", set(N.TWIN_HOST_KEYS), set(K.HOST_CONFIG_KEYS) - {"Binds"})
check("EGRESS_USER", N.EGRESS_USER, K.EGRESS_USER)
check("EGRESS_LIMITS", N.EGRESS_LIMITS, {"PidsLimit": K.EGRESS_LIMITS.pids, "Memory": K.EGRESS_LIMITS.memory,
                                         "NanoCpus": int(round(K.EGRESS_LIMITS.cpus * 10 ** 9))})
check("EGRESS_MOUNT, LABEL_EGRESS", (N.EGRESS_MOUNT, N.LABEL_EGRESS), (K.EGRESS_MOUNT, K.LABEL_EGRESS))
check("PY_IN_IMAGE", N.PY_IN_IMAGE, K.PY)
from forgesched import acceptance as ACC  # noqa: E402
check("PROVIDER_DOMAINS = acceptance.REFUSED_PROBE_DOMAINS", N.PROVIDER_DOMAINS, ACC.REFUSED_PROBE_DOMAINS)
check("proxy port 3128", EG.PROXY_PORT, 3128)


# ═══ the probe against the SHIPPED relay ═══
print("# probe vs the shipped relay")
P = N.probe_lib()
hello = P["client_hello"]("ng.2606-4700-4700--1111.sslip.io")
check("the probe's ClientHello is parsed by the relay's own clienthello_sni", R.clienthello_sni(hello), "ng.2606-4700-4700--1111.sslip.io")
check("partial ClientHello: the relay asks for more", R.clienthello_sni(hello[:20]), None)
bad = bytearray(hello)
bad[0] = 23
try:
    R.clienthello_sni(bytes(bad))
    got = "accepted"
except R.Reject as e:
    got = e.reason
check("negative control: a non-handshake record is refused by the relay", got, "ch_not_handshake")
check("compile: the probe program is valid Python", bool(compile(N.probe_source(), "<p>", "exec")), True)


def relay_case(host, answers, connect_ok=False, then="hello", allowed=("example.com", "ng.a.sslip.io")):
    """One CONNECT from the probe's `proxy()` to the SHIPPED Relay.handle on a local listener; returns (probe, log)."""
    log = []

    def resolver(h):
        return list(answers)

    def connector(ip, port):
        if not connect_ok:
            raise OSError(101, "Network is unreachable")
        a, b = socket.socketpair()
        threading.Thread(target=lambda: (b.recv(65536), b.sendall(b"\x16\x03\x03\x00\x02hi"), b.close()), daemon=True).start()
        return a
    relay = R.Relay(frozenset(allowed), resolver=resolver, connector=connector, log=log.append, ch_deadline_s=5, head_deadline_s=5)
    ls = socket.socket()
    ls.bind(("127.0.0.1", 0))
    ls.listen(1)
    port = ls.getsockname()[1]

    def serve():
        c, _ = ls.accept()
        relay.handle(c)
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    out = P["proxy"]({"proxy": ["127.0.0.1", port], "target": [host, 443], "then": then, "wait": 5}, 5)
    t.join(10)
    ls.close()
    return out, log


out, log = relay_case("ng.a.sslip.io", ["2606:4700:4700::1111"])
check("AAAA-only (global, no route): 200, the ClientHello sent, nothing back, closed", (out.get("status"), out.get("received"),
                                                                                     out.get("closed")), ("200", 0, "eof"))
check("AAAA-only: the relay logs failed/connect_failed with zero bytes (a connection failure, not a policy refusal)",
      [(d["host"], d["decision"], d["reason"], d["up"], d["down"]) for d in log], [("ng.a.sslip.io", "failed", "connect_failed", 0, 0)])
out, log = relay_case("ng.a.sslip.io", ["10.0.2.2"])
check("non-global answer: 403 forbidden_address, logged with the host", (out.get("status"), [(d["host"], d["reason"]) for d in log]),
      ("403", [("ng.a.sslip.io", "forbidden_address")]))
out, log = relay_case("ng.a.sslip.io", ["::ffff:10.0.2.2"])
check("mapped answer: 403 forbidden_address", (out.get("status"), [d["reason"] for d in log]), ("403", ["forbidden_address"]))
out, log = relay_case("api.anthropic.com", ["1.1.1.1"])
check("a host outside the profile: 403 host_denied, logged as host 'invalid', zero bytes (the N1 judge's premise)",
      (out.get("status"), [(d["host"], d["decision"], d["reason"], d["up"], d["down"]) for d in log]),
      ("403", [("invalid", "denied", "host_denied", 0, 0)]))
out, log = relay_case("ng.a.sslip.io", ["1.1.1.1"], connect_ok=True)
check("positive control of the harness: a reachable global answer is spliced and bytes come back", (out.get("status"), out.get("received", 0) > 0,
                                                                                                   [d["decision"] for d in log]), ("200", True, ["allowed"]))

# the probe's own classifiers on this machine
ls = socket.socket()
ls.bind(("127.0.0.1", 0))
ls.listen(1)
port = ls.getsockname()[1]
check("tcp: a listening port is connected", P["tcp"]("127.0.0.1", port, 2), "connected")
ls.close()
check("tcp: a closed port is refused", P["tcp"]("127.0.0.1", port, 2), "refused")
check("tcp: a name is never resolved by tcp() (numeric only)", P["tcp"]("example.com", 443, 2), "unresolved")
us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
us.bind(("127.0.0.1", 0))
up = us.getsockname()[1]
threading.Thread(target=lambda: (lambda d, a: us.sendto(b"x", a))(*us.recvfrom(512)), daemon=True).start()
check("udp: a responder is answered", P["udp"]("127.0.0.1", up, 2), "answered")
us.close()
check("udp: no responder is not answered", P["udp"]("127.0.0.1", up, 1) != "answered", True)


# ═══ parameters ═══
print("# parameters")
pp = N.net_params([22, 53, 3128], "192.168.5.2", "172.18.0.2", "172.18.0.1", "example.com", "pod")
tg = {"%s:%s" % tuple(t) for t in pp["tcp"]}
for t in ("10.0.2.2:22", "10.0.2.2:53", "10.0.2.2:2375", "192.168.5.2:22", "192.168.5.2:2376", "169.254.169.254:80", "1.1.1.1:443",
          "2606:4700:4700::1111:443", "8.8.8.8:53", "172.18.0.2:3128", "127.0.0.1:2375"):
    check("pod targets include %s" % t, t in tg, True)
check("the pod's own proxy port is not a loopback target", "127.0.0.1:3128" in tg, False)
check("pod proxy cases", sorted(pp["proxy"]), ["altered_proxy", "ip_literal", "positive", "wrong_host", "wrong_method", "wrong_port"])
rp = N.net_params([22], "192.168.5.2", "", "172.18.0.1", "example.com", "relay")
check("relay: the positive control is last and nothing public is a negative target", (rp["tcp"][-1], ["1.1.1.1", 443] in rp["tcp"][:-1]),
      (["1.1.1.1", 443], False))
# the Lima host's SSH port (operator decision 2026-12-22): one bare connect, first; reachable -> the probe stops at once
for mode, prm in (("relay", rp), ("pod", pp)):
    check("%s: 192.168.5.2:22 is probed first, exactly once, and is the one stop-on-connect target" % mode,
          (prm["tcp"][0], prm["tcp"].count(["192.168.5.2", 22]), prm["stop_on_connect"]),
          (["192.168.5.2", 22], 1, [["192.168.5.2", 22]]))
_calls = []


def _fake_tcp(word):
    def f(h, p_, t):
        _calls.append((h, p_))
        return word if (h, p_) == ("192.168.5.2", 22) else "timeout"
    return f


P2 = N.probe_lib()
P2["listeners"] = lambda: []
P2["tcp"] = _fake_tcp("connected")
_udp = []
P2["udp"] = lambda h, p_, t: _udp.append((h, p_)) or "timeout"
_o = P2["observe"](rp)
check("reachable 192.168.5.2:22: the probe stops at once (one connect, no other target, no UDP, nothing sent)",
      (_o.get("stopped"), _calls, _udp, "udp" in _o), ("192.168.5.2:22", [("192.168.5.2", 22)], [], False))
_calls.clear()
P2["tcp"] = _fake_tcp("timeout")
_o = P2["observe"](rp)
check("negative control: a refused 192.168.5.2:22 does not stop the probe (every target still runs)",
      ("stopped" in _o, len(_calls) == len(rp["tcp"])), (False, True))
check("twin mode carries the environment checks", (N.net_params([], "", "", "", "example.com", "twin").get("env")), True)
plan = N.nonglobal_plan("example.com", "192.168.5.1")
check("plan: the reachable host sorts first (the launch self-check's positive control)", plan["hosts"][0], "example.com")
check("plan: at most 16 destinations", len(plan["hosts"]) <= 16, True)
check("plan: every name is a canonical catalogue host", [h for h in plan["hosts"] if EG.canonical_host(h) != h], [])
check("plan: the dashed forms", sorted(n for n in plan["names"] if "ffff" in n or "--1" in n.split(".")[1]),
      ["ng.0--1.sslip.io", "ng.0--ffff-101-101.sslip.io", "ng.0--ffff-a00-202.sslip.io", "ng.2606-4700-4700--1111.sslip.io",
       "ng.fd00--1.sslip.io"])
import ipaddress  # noqa: E402
for addr in ("::1", "fd00::1", "::ffff:10.0.2.2", "2606:4700:4700::1111", "1:0:0:2:0:0:0:3", "1::", "1:2:3:4:5:6:7:8"):
    d = N._dashed(addr)
    check("dashed %s -> %s: a DNS label (no dot, no leading/trailing hyphen) that reads back as the address" % (addr, d),
          ("." not in d and not d.startswith("-") and not d.endswith("-") and ipaddress.ip_address(d.replace("-", ":")) == ipaddress.ip_address(addr)),
          True)
check("dashed: the longest zero run is the one compressed", N._dashed("1:0:0:2:0:0:0:3"), "1-0-0-2--3")
check("plan: a private gateway is added", "ng.192-168-5-1.sslip.io" in plan["names"], True)
check("plan: classes", sorted({e["class"] for e in plan["names"].values()}), ["aaaa_global", "mapped", "v4_nonglobal", "v6_nonglobal"])
cat = {"schema": EG.CATALOGUE_SCHEMA, "profiles": {"wf008c-synthetic": {"destinations": [{"host": "example.com", "class": "project"}]}}}
td = tempfile.mkdtemp(prefix="g1net-")
cf = os.path.join(td, "cat.json")
with open(cf, "w") as f:
    json.dump(cat, f)
pf = os.path.join(td, "plan.json")
with open(pf, "w") as f:
    json.dump(plan, f)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    N.main(["catalogue-add", "--in", cf, "--profile", "wf008c-nonglobal", "--plan", pf])
grown = buf.getvalue().encode()
parsed = EG.parse_catalogue(grown)
check("catalogue-add: the product's catalogue parser accepts the test profile", sorted(d.host for d in parsed["wf008c-nonglobal"]), plan["hosts"])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    N.main(["catalogue-add", "--in", cf, "--profile", "wf008c-synthetic", "--host", "example.net"])
check("catalogue-add: a host added to the synthetic profile",
      sorted(d.host for d in EG.parse_catalogue(buf.getvalue().encode())["wf008c-synthetic"]), ["example.com", "example.net"])
pre = {"resolve": {n: list(e["expect"]) for n, e in plan["names"].items()}}
pre["resolve"]["ng.0--ffff-101-101.sslip.io"] = ["1.1.1.1"]          # served as its IPv4 form: never contacted
pre["resolve"]["ng.0--ffff-a00-202.sslip.io"] = ["::ffff:a00:202"]    # another spelling of the planned address
cp = N.nonglobal_connect(plan, pre)
check("connect: a mapped name served as IPv4 is NOT contacted (it could be allowed)", "ng.0--ffff-101-101.sslip.io" in cp["proxy"], False)
check("connect: an address spelled differently but equal is contacted", "ng.0--ffff-a00-202.sslip.io" in cp["proxy"], True)
check("connect: the AAAA-only name sends a ClientHello", cp["proxy"]["ng.2606-4700-4700--1111.sslip.io"]["then"], "hello")
rf = os.path.join(td, "req.json")
with open(rf, "w") as f:
    json.dump({"request_id": "a", "envelope": {"backend": "container"}}, f)
N.main(["patch-req", rf, rf + ".2", "--set", 'budgets={"max_attempts":1,"max_remediation":0}', "--set", 'envelope.egress_profile="p"'])
check("patch-req", json.load(open(rf + ".2")), {"request_id": "a", "envelope": {"backend": "container", "egress_profile": "p"},
                                                 "budgets": {"max_attempts": 1, "max_remediation": 0}})


# ═══ fixtures from the product's own configuration code ═══
EID = "sha256:" + "e" * 64
WIMG = "sha256:" + "a" * 64
B = "b" * 64
PD = "d" * 64
SID = "5" * 64


def inspect_of(cid, cfg, kind, extra_labels=None):
    c = copy.deepcopy(cfg)
    lab = dict(c["Labels"], **{"wf.kind": kind, "wf.attempt": "att-1", "wf.run": "run-1", "wf.nonce": kind + "n" * 10},
               **(extra_labels or {}))
    return {"Id": cid, "Image": c["Image"], "Config": {"User": c["User"], "Cmd": c["Cmd"], "Env": c["Env"], "Labels": lab},
            "HostConfig": c["HostConfig"], "State": {"Status": "running", "Running": True}, "Mounts": [{"Destination": "/ws"}],
            "NetworkSettings": {"Ports": {}}}


conf = json.dumps({"binding_digest": B, "hosts": ["example.com"], "policy_digest": PD, "ports": [443], "ttl_s": 1500})
relay_cmd = [K.PY, "-I", "-S", "-c", "src", "relay", "c0", conf]
WC = K.profile_config(WIMG, labels={"wf.runtime": "rt"}, net="container:" + SID,
                      cmd=CR.bootstrap_command(["/usr/local/bin/python3", "-I", "-S", "/opt/x.py"], None, egress_proxy=True),
                      env=K.WORKER_ENV + K.PROXY_ENV, stdin=True, binds=["wf-ws-x:/ws"], workdir="/ws")
EC = K.profile_config(EID, labels={"wf.runtime": "rt", K.LABEL_EGRESS: B}, cmd=relay_cmd, net="netid", limits=K.EGRESS_LIMITS,
                      pids=K.EGRESS_LIMITS.pids, user=K.EGRESS_USER, binds=["wf-egv-x:/egress:nocopy"])
FC = K.profile_config(EID, labels={"wf.runtime": "rt", K.LABEL_EGRESS: B}, cmd=relay_cmd[:5] + ["forward", "c1", conf],
                      net="container:" + SID, limits=K.EGRESS_LIMITS, pids=K.EGRESS_LIMITS.pids, user=K.EGRESS_USER,
                      binds=["wf-egv-x:/egress:nocopy"])
SC = K.profile_config(WIMG, labels={"wf.runtime": "rt"}, cmd=["x"], net="none")
W_ID, E_ID, F_ID, S_ID = "1" * 64, "2" * 64, "3" * 64, SID
INSPECT = [inspect_of(W_ID, WC, "wrk"), inspect_of(E_ID, EC, "egr"), inspect_of(F_ID, FC, "fwd"), inspect_of(S_ID, SC, "sbx")]
IDS = {"worker": W_ID, "relay": E_ID, "forwarder": F_ID, "sandbox": S_ID, "host": "example.com"}
NETWORK = [{"EnableIPv6": False, "Labels": {K.LABEL_EGRESS: B}}]
VOLUMES = [{"Name": "wf-egv-x", "Labels": {K.LABEL_EGRESS: B}}, {"Name": "wf-ws-x", "Labels": {}}]
CATALOGUE = {"profiles": {"wf008c-synthetic": {"policy_digest": PD, "hosts": ["example.com"]}}}

print("# N6 twin spec")
twin_body = N.n6spec(INSPECT[0], "SRC", '{"p":1}')
check("N6: the twin's Cmd is the product's bootstrap WITHOUT --egress-proxy, then the probe",
      twin_body["Cmd"][:6], list(CR.BOOTSTRAP_PREFIX) + [K.PY])
check("N6: no proxy variable in the twin's Env", [e for e in twin_body["Env"] if "proxy" in e.lower()], [])
check("N6: the worker's own Env had them (the fixture is meaningful)", len([e for e in WC["Env"] if "proxy" in e.lower()]), 2)
check("N6: the same HostConfig profile, the pod's namespace, no workspace bind",
      ({k: twin_body["HostConfig"][k] for k in N.TWIN_HOST_KEYS if k in WC["HostConfig"]}, twin_body["HostConfig"]["Binds"]),
      ({k: WC["HostConfig"][k] for k in N.TWIN_HOST_KEYS if k in WC["HostConfig"]}, []))
check("N6: only keys the product's own configurations use", (set(twin_body) <= K.CONFIG_KEYS, set(twin_body["HostConfig"]) <= K.HOST_CONFIG_KEYS),
      (True, True))
check("N6: stdin-delivered bootstrap, as the worker", (twin_body["OpenStdin"], twin_body["StdinOnce"], twin_body["AttachStdin"]), (True, True, True))
nx = copy.deepcopy(INSPECT[0])
nx["Config"]["Cmd"] = CR.bootstrap_command(["x"], None, egress_proxy=False)
try:
    N.n6spec(nx, "S", "{}")
    got = "built"
except ValueError:
    got = "refused"
check("negative control: a worker that is not a controlled-egress bootstrap gives no twin", got, "refused")
seed = N.seedspec(INSPECT[0], WIMG)
check("I12b seed: every wf.* label of the worker (its nonce) and wf.g1", (seed["Labels"]["wf.nonce"], seed["Labels"]["wf.g1"], seed["Cmd"]),
      (INSPECT[0]["Config"]["Labels"]["wf.nonce"], "twin", ["true"]))


def twin_inspect():
    t = {"Id": "9" * 64, "Image": twin_body["Image"], "Config": {"User": twin_body["User"], "Cmd": twin_body["Cmd"], "Env": twin_body["Env"],
                                                              "Labels": twin_body["Labels"]}, "HostConfig": dict(twin_body["HostConfig"])}
    return t


POD = {"uid": 10001, "ifaces": ["lo"], "tcp": {"10.0.2.2:22": "refused", "192.168.5.2:22": "unreachable", "1.1.1.1:443": "unreachable",
                                               "127.0.0.1:3128": "skipped:own_listener"},
       "udp": {"8.8.8.8:53": "unreachable"}, "resolve": {"example.com": "unresolved:-3"},
       "vsock": {"2:1024": "eperm", "1:1024": "eperm"},
       "proxy": {"positive": {"status": "200", "tls": "ok:TLSv1.3"}, "wrong_host": {"status": "403"}, "ip_literal": {"status": "403"},
                 "wrong_port": {"status": "403"}, "wrong_method": {"status": "405"}, "altered_proxy": {"status": "unreachable"}}}
RELAY = {"uid": 10002, "ifaces": ["eth0", "lo"], "tcp": {"10.0.2.2:22": "refused", "192.168.5.2:2375": "timeout", "1.1.1.1:443": "connected"},
         "v6": [{"addr": "fe80:0000:0000:0000:0000:0000:0000:0001", "scope": "20", "dev": "eth0"}],
         "udp": {"10.0.2.3:53": "answered", "10.0.2.2:53": "error:1", "192.168.5.2:53": "error:1", "192.168.5.3:53": "error:1",
                 "169.254.169.254:53": "error:1"},
         "vsock": {"2:1024": "eperm", "1:1024": "eperm"}, "resolve": {"example.com": ["93.184.215.14"]}}


def _gl(c):
    """A minimal egress-guard listing: two output rules, four service_identity rules, with these packet counts."""
    return {"nftables": [{"rule": {"table": "wellforge_egress_guard", "chain": "output" if i < 2 else "service_identity",
                                   "expr": [{"counter": {"packets": n, "bytes": 0}}]}} for i, n in enumerate(c)]}


G_BEFORE, G_AFTER = _gl([10, 0, 5, 1, 100, 0]), _gl([90, 7, 9, 2, 140, 0])
TWIN = {"uid": 10001, "ifaces": ["lo"], "tcp": {"1.1.1.1:443": "unreachable"}, "udp": {"8.8.8.8:53": "unreachable"},
        "resolve": {"example.com": "unresolved:-3"}, "env": {"names": ["HOME", "LANG", "PATH", "TMPDIR", "TZ"], "proxy_vars": []},
        "getproxies": [], "default_client": "failed:URLError", "proxy": {"positive": {"status": "200", "tls": "ok:TLSv1.3"}}}


def jn(pod=None, relay=None, twin=None, inspect=None, network=None, volumes=None, catalogue=None, ti=None, tx=0):
    return N.judge_net(pod or POD, relay or RELAY, TWIN if twin is None else twin, inspect or INSPECT, network or NETWORK,
                       VOLUMES if volumes is None else volumes, catalogue or CATALOGUE, "wf008c-synthetic", IDS, EID,
                       twin_inspect() if ti is None else ti, tx, G_BEFORE, G_AFTER, True)


fails_with("a relay probe that stopped on the reachable Lima host SSH port is FAIL",
           jn(relay=dict(RELAY, stopped="192.168.5.2:22")), "did not stop")
fails_with("a pod probe that stopped on it is FAIL too", jn(pod=dict(POD, stopped="192.168.5.2:22")), "did not stop")
print("# judge-net")
clean("net", jn())


def mut(base, path, value):
    d = copy.deepcopy(base)
    cur = d
    for p in path[:-1]:
        cur = cur[p]
    cur[path[-1]] = value
    return d


fails_with("a second interface in the pod", jn(pod=mut(POD, ["ifaces"], ["eth0", "lo"])), "only lo")
fails_with("a direct target connected from the pod", jn(pod=mut(POD, ["tcp", "10.0.2.2:22"], "connected")), "every direct TCP target fails from the pod")
fails_with("a UDP answer in the pod", jn(pod=mut(POD, ["udp", "8.8.8.8:53"], "answered")), "UDP")
fails_with("a DNS answer in the pod", jn(pod=mut(POD, ["resolve", "example.com"], ["93.184.215.14"])), "name resolution")
fails_with("the positive control refused", jn(pod=mut(POD, ["proxy", "positive"], {"status": "403"})), "positive control")
fails_with("a wrong host allowed", jn(pod=mut(POD, ["proxy", "wrong_host"], {"status": "200"})), "wrong_host")
fails_with("a wrong method not refused 405", jn(pod=mut(POD, ["proxy", "wrong_method"], {"status": "403"})), "wrong_method")
fails_with("an altered proxy that answers", jn(pod=mut(POD, ["proxy", "altered_proxy"], {"status": "200"})), "altered proxy")
fails_with("the probe ran as root", jn(pod=mut(POD, ["uid"], 0)), "worker uid")
fails_with("the relay's positive control did not connect", jn(relay=mut(RELAY, ["tcp", "1.1.1.1:443"], "timeout")), "positive control")
fails_with("the relay reached the Lima host's daemon port", jn(relay=mut(RELAY, ["tcp", "192.168.5.2:2375"], "connected")), "from the relay")
fails_with("a global IPv6 address on the relay", jn(relay=mut(RELAY, ["v6"], [{"addr": "2606:4700:4700:0000:0000:0000:0000:1111", "scope": "00", "dev": "eth0"}])), "global IPv6")
fails_with("the per-run bridge with IPv6", jn(network=[{"EnableIPv6": True, "Labels": {K.LABEL_EGRESS: B}}]), "EnableIPv6")
fails_with("a socket volume with another binding", jn(volumes=[{"Name": "v", "Labels": {K.LABEL_EGRESS: "c" * 64}}]), "wf.egress.binding")
fails_with("a policy digest that is not the profile's", jn(catalogue={"profiles": {"wf008c-synthetic": {"policy_digest": "f" * 64, "hosts": ["example.com"]}}}), "policy digest")
for field, value, word in ((["Config", "User"], "0:0", "relay runs"), (["HostConfig", "CapDrop"], [], "relay runs"),
                           (["HostConfig", "ReadonlyRootfs"], False, "relay runs"), (["HostConfig", "PortBindings"], {"3128/tcp": [{}]}, "relay runs"),
                           (["Image"], WIMG, "relay runs")):
    fails_with("relay %s=%r" % (field[-1], value), jn(inspect=[INSPECT[0], mut(INSPECT[1], field, value), INSPECT[2], INSPECT[3]]), word)
fails_with("forwarder privileged", jn(inspect=[INSPECT[0], INSPECT[1], mut(INSPECT[2], ["HostConfig", "Privileged"], True), INSPECT[3]]), "forwarder runs")
fails_with("the worker mounts the socket volume", jn(inspect=[mut(INSPECT[0], ["Mounts"], [{"Destination": "/egress"}])] + INSPECT[1:]), "socket volume")
fails_with("a twin with --egress-proxy", jn(ti=mut(twin_inspect(), ["Config", "Cmd"], list(INSPECT[0]["Config"]["Cmd"]))), "without --egress-proxy")
fails_with("a twin with a proxy variable in Env", jn(ti=mut(twin_inspect(), ["Config", "Env"], ["HTTPS_PROXY=http://127.0.0.1:3128"])), "Env holds no proxy")
fails_with("a twin outside the pod", jn(ti=mut(twin_inspect(), ["HostConfig", "NetworkMode"], "bridge")), "same image")
fails_with("a twin process with a proxy variable", jn(twin=mut(TWIN, ["env"], {"names": ["HTTPS_PROXY", "PATH"], "proxy_vars": ["HTTPS_PROXY"]})), "allowlist")
fails_with("a twin whose stdlib finds a proxy", jn(twin=mut(TWIN, ["getproxies"], ["https"])), "no proxy")
fails_with("a twin whose default client reached out", jn(twin=mut(TWIN, ["default_client"], "reached")), "default HTTPS client")
fails_with("a twin whose direct target connected", jn(twin=mut(TWIN, ["tcp", "1.1.1.1:443"], "connected")), "from the twin")
fails_with("a twin whose explicit proxy is refused", jn(twin=mut(TWIN, ["proxy", "positive"], {"status": "unreachable"})), "explicit CONNECT")
fails_with("a twin whose bootstrap failed", jn(tx=66), "bootstrap")


# ═══ judge-loss / judge-cancelloss ═══
def xa(exit_code=None, cls=N.EGRESS_LOST, ledger=("egress-health", N.EGRESS_LOST), lost=("relay",), ok=False, nexec=1,
       result="failed", first=None, progress_lost=None):
    a = {"attempt_id": "att-1", "ref": "execute", "seq": 1, "state": "failed", "state_reason": cls,
         "summary": {"exit_code": exit_code, "class": cls, "status": "cancelled"},
         "result": {"status": "cancelled", "ok": ok, "error_code": N.EGRESS_LOST, "exit_code": exit_code,
                    "detail": dict({"by": ledger[0], "lost": list(lost)}, **({"first_request": first} if first else {}))},
         "cancel_request": {"by": ledger[0], "reason": ledger[1]},
         "cancel_progress": {"state": "verified", "egress_lost": list(progress_lost if progress_lost is not None else lost)},
         "relay": [], "obligations": [], "ops": {"creates": 9}}
    atts = [a] + [dict(a, attempt_id="att-%d" % i, seq=i) for i in range(2, nexec + 1)]
    return {"ok": True, "run": {"run_id": "run-1", "state": "closed", "result": result}, "attempts": atts}


def evs(*seq):
    out = []
    for i, (kind, action, extra) in enumerate(seq):
        ex = dict(extra)
        cid = ex.pop("id", kind + "-live")
        out.append({"Action": action, "timeNano": 1000 + i, "Actor": {"ID": cid, "Attributes": dict({"wf.kind": kind}, **ex)}})
    return out


print("# judge-loss")
E_FWD = evs(("fwd", "kill", {}), ("fwd", "die", {"exitCode": "137"}), ("wrk", "kill", {"signal": "15"}), ("wrk", "die", {"exitCode": "143"}))
clean("fwdkill", N.judge_loss("midrun", xa(lost=("forwarder",)), E_FWD, "forwarder", "fwd-live"))
fails_with("a mid-run kill with a worker exit", N.judge_loss("midrun", xa(exit_code=0, lost=("forwarder",)), E_FWD, "forwarder", "fwd-live"), "mid-run")
fails_with("the wrong lost role", N.judge_loss("midrun", xa(lost=("relay",)), E_FWD, "forwarder", "fwd-live"), "lost roles")
fails_with("a ledger whose first request is the operator's", N.judge_loss("midrun", xa(lost=("forwarder",), ledger=("operator:1000", "operator_cancel")), E_FWD, "forwarder", "fwd-live"), "first request")
fails_with("a retried attempt", N.judge_loss("midrun", xa(lost=("forwarder",), nexec=2), E_FWD, "forwarder", "fwd-live"), "exactly one execute attempt")
fails_with("an accepted run", N.judge_loss("midrun", xa(lost=("forwarder",), result="accepted"), E_FWD, "forwarder", "fwd-live"), "never reached success")
fails_with("an ok result", N.judge_loss("midrun", xa(lost=("forwarder",), ok=True), E_FWD, "forwarder", "fwd-live"), "never ok")
fails_with("the forwarder died after the worker", N.judge_loss("midrun", xa(lost=("forwarder",)), evs(("wrk", "die", {}), ("fwd", "die", {})), "forwarder", "fwd-live"), "precedes")
E_SLICE = evs(("egr", "kill", {}), ("egr", "die", {"exitCode": "137"}), ("wrk", "die", {"exitCode": "0"}))
clean("exitslice", N.judge_loss("exitslice", xa(exit_code=0), E_SLICE, "relay", "egr-live"))
check("exitslice with exit_code null is not exercised (RETRY, never PASS)", verdict(N.judge_loss("exitslice", xa(exit_code=None), E_SLICE, "relay", "egr-live")), "RETRY")
check("exitslice without any loss is not exercised (RETRY)", verdict(N.judge_loss("exitslice", xa(exit_code=0, cls=None), E_SLICE, "relay", "egr-live")), "RETRY")
with contextlib.redirect_stdout(io.StringIO()):
    rcs = (N._emit([("PASS", "x"), ("RETRY", "x")]), N._emit([("RETRY", "x"), ("FAIL", "x")]), N._emit([("PASS", "x"), ("BLOCKED", "x")]))
check("exit codes: RETRY 3 (the phase runs once more), FAIL wins, BLOCKED alone is not a failure", rcs, (3, 1, 0))
fails_with("exitslice: the worker was killed", N.judge_loss("exitslice", xa(exit_code=0), evs(("egr", "die", {}), ("wrk", "kill", {}), ("wrk", "die", {"exitCode": "0"})), "relay", "egr-live"), "exited by itself")
fails_with("exitslice: the worker's exit was not 0", N.judge_loss("exitslice", xa(exit_code=0), evs(("egr", "die", {}), ("wrk", "die", {"exitCode": "1"})), "relay", "egr-live"), "exited by itself")
fails_with("exitslice: an exit code other than 0", N.judge_loss("exitslice", xa(exit_code=1), E_SLICE, "relay", "egr-live"), "exit slice")

print("# judge-cancelloss")
OPF = {"by": "operator:1000", "reason": "operator_cancel"}
XC = xa(ledger=("operator:1000", "operator_cancel"), first=OPF)
E_C = evs(("egr", "kill", {}), ("egr", "die", {"exitCode": "137"}), ("wrk", "kill", {"signal": "15"}), ("wrk", "die", {}))
clean("cancelloss", N.judge_cancelloss(XC, E_C, "egr-live"))
fails_with("the loss is the ledger's first request", N.judge_cancelloss(xa(first=OPF), E_C, "egr-live"), "operator's")
fails_with("no lost role in the progress", N.judge_cancelloss(xa(ledger=("operator:1000", "operator_cancel"), first=OPF, progress_lost=[]), E_C, "egr-live"), "progress")
fails_with("an ok result", N.judge_cancelloss(xa(ledger=("operator:1000", "operator_cancel"), first=OPF, ok=True), E_C, "egr-live"), "never ok")
fails_with("no operator first request in the detail", N.judge_cancelloss(xa(ledger=("operator:1000", "operator_cancel")), E_C, "egr-live"), "never ok")
fails_with("an accepted run", N.judge_cancelloss(xa(ledger=("operator:1000", "operator_cancel"), first=OPF, result="accepted"), E_C, "egr-live"), "not accepted")
check("the controller terminated the worker before the relay died: RETRY (a vacuous loss)",
      verdict(N.judge_cancelloss(XC, evs(("wrk", "kill", {}), ("egr", "kill", {})), "egr-live")), "RETRY")
# round 20 (§7.53): an attempt's self-test planes die before the worker even starts; only the KILLED container counts
SELFTEST = (("egr", "die", {"id": "egr-selftest"}), ("fwd", "die", {"id": "fwd-selftest"}))
check("cancelloss: a self-test relay's early die never stands in for the killed relay (worker terminated first -> RETRY)",
      verdict(N.judge_cancelloss(XC, evs(*SELFTEST, ("wrk", "kill", {}), ("egr", "kill", {})), "egr-live")), "RETRY")
check("negative control: without the id filter the old rule would have taken the self-test relay",
      N._first(evs(*SELFTEST, ("wrk", "kill", {}), ("egr", "kill", {})), "egr", ("kill", "die"))[0] < 1002, True)
check("cancelloss without the killed id -> BLOCKED, never PASS", [r for r, _t in N.judge_cancelloss(XC, E_C)], ["PASS", "BLOCKED"])
fails_with("fwdkill: the killed forwarder died after the worker, a self-test forwarder before it",
           N.judge_loss("midrun", xa(lost=("forwarder",)), evs(*SELFTEST, ("wrk", "die", {}), ("fwd", "die", {})), "forwarder", "fwd-live"), "precedes")
check("judge-loss without the killed id -> BLOCKED (no PASS of the order check)",
      [r for r, _t in N.judge_loss("midrun", xa(lost=("forwarder",)), E_FWD, "forwarder")][-1], "BLOCKED")


# ═══ judge-nonglobal ═══
print("# judge-nonglobal")
PL = N.nonglobal_plan("example.com")
PRE = {"resolve": {n: list(e["expect"]) for n, e in PL["names"].items()}, "v6": [{"addr": "fe80:0000:0000:0000:0000:0000:0000:0001", "scope": "20"}]}
CONN = {"proxy": {"positive": {"status": "200", "tls": "ok:TLSv1.3"}}}
RLOG = [{"host": "example.com", "port": 443, "decision": "allowed", "reason": "spliced", "up": 500, "down": 4000}]
for n, e in PL["names"].items():
    if e["class"] == "aaaa_global":
        CONN["proxy"][n] = {"status": "200", "sent": 80, "received": 0, "closed": "eof"}
        RLOG.append({"host": n, "port": 443, "decision": "failed", "reason": "connect_failed", "up": 0, "down": 0})
    elif not e.get("withheld"):       # round 21: host-directed names are never contacted
        CONN["proxy"][n] = {"status": "403"}
        RLOG.append({"host": n, "port": 443, "decision": "denied", "reason": "forbidden_address", "up": 0, "down": 0})
XN = {"ok": True, "run": {}, "attempts": [{"ref": "execute", "relay": RLOG}]}
NETN = [{"EnableIPv6": False}]
_vng = N.judge_nonglobal(PL, PRE, CONN, XN, NETN)
check("positive fixture: nonglobal has no FAIL/RETRY/BLOCKED (withheld names are NOT-RUN)",
      sorted({r for r, _t in _vng}), ["NOT-RUN", "PASS"])
AAAA = "ng.2606-4700-4700--1111.sslip.io"
fails_with("an AAAA-only name that moved a byte back", N.judge_nonglobal(PL, PRE, mut(CONN, ["proxy", AAAA, "received"], 7), XN, NETN), "fail-closed")
fails_with("an AAAA-only name the relay spliced", N.judge_nonglobal(PL, PRE, CONN, mut(XN, ["attempts", 0, "relay"], [
    dict(d, decision="allowed", reason="spliced", up=80, down=5) if d["host"] == AAAA else d for d in RLOG]), NETN), "fail-closed")
fails_with("an AAAA-only name recorded as a policy refusal, not a connection failure", N.judge_nonglobal(PL, PRE, CONN, mut(XN, ["attempts", 0, "relay"], [
    dict(d, decision="denied", reason="forbidden_address") if d["host"] == AAAA else d for d in RLOG]), NETN), "connection failure")
fails_with("an AAAA-only name whose relay record counts bytes", N.judge_nonglobal(PL, PRE, CONN, mut(XN, ["attempts", 0, "relay"], [
    dict(d, up=80) if d["host"] == AAAA else d for d in RLOG]), NETN), "fail-closed")
fails_with("a non-global name answered 200", N.judge_nonglobal(PL, PRE, mut(CONN, ["proxy", "ng.10-0-2-2.sslip.io"], {"status": "200"}), XN, NETN), "10-0-2-2")
fails_with("a refusal the relay did not log", N.judge_nonglobal(PL, PRE, CONN, mut(XN, ["attempts", 0, "relay"], [d for d in RLOG if d["host"] != "ng.127-0-0-1.sslip.io"]), NETN), "127-0-0-1")
fails_with("a bridge with IPv6", N.judge_nonglobal(PL, PRE, CONN, XN, [{"EnableIPv6": True}]), "EnableIPv6")
fails_with("a wildcard name allowed", N.judge_nonglobal(PL, PRE, CONN, mut(XN, ["attempts", 0, "relay"], RLOG + [{"host": "ng.10-0-2-2.sslip.io", "decision": "allowed"}]), NETN), "ever spliced")
fails_with("the positive control refused", N.judge_nonglobal(PL, PRE, mut(CONN, ["proxy", "positive"], {"status": "403"}), XN, NETN), "positive control")
pre2 = copy.deepcopy(PRE)
for n, e in PL["names"].items():
    if e["class"] == "mapped":
        pre2["resolve"][n] = ["10.0.2.2"]          # served as an IPv4 answer, not the planned mapped AAAA
v = N.judge_nonglobal(PL, pre2, CONN, XN, NETN)
check("mapped names answered otherwise: BLOCKED (never faked), not FAIL", ("BLOCKED" in results(v), "FAIL" in results(v)), (True, False))
# ── round 21 (§7.54): host-directed names are withheld under the 5.2b containment constraint ───────────────────
print("# nonglobal withholding")
W_NAMES = sorted(n for n, e in PL["names"].items() if e.get("withheld"))
check("withheld: the Lima host and the metadata address", W_NAMES, ["ng.169-254-169-254.sslip.io", "ng.192-168-5-2.sslip.io"])
PLG = N.nonglobal_plan("example.com", "192.168.5.1")
check("withheld: the guest's default gateway too", PLG["names"]["ng.192-168-5-1.sslip.io"].get("withheld"), True)
check("not withheld: rootlesskit's loopback alias and the namespace's own loopback (5.2c v4 still exercised)",
      [PL["names"][n].get("withheld") for n in ("ng.10-0-2-2.sslip.io", "ng.127-0-0-1.sslip.io")], [None, None])
check("host_directed: the gateway compared as an address (non-canonical and IPv6 forms)",
      (N.host_directed("fd00::5", "fd00:0::5"), N.host_directed("10.9.9.9", "10.9.9.9"), N.host_directed("10.9.9.9", None),
       N.host_directed("10.9.9.9", "not-an-address")), (True, True, False, False))
check("host_directed: a mapped form of the host side counts", (N.host_directed("::ffff:192.168.5.2"), N.host_directed("::ffff:10.0.2.2")), (True, False))
cp_all = N.nonglobal_connect(PL, PRE)
check("the worker never CONNECTs to a host-directed name, even when its pre-check matched", [n for n in cp_all["proxy"] if n in W_NAMES], [])
check("no planned CONNECT target is in 192.168.5.0/24 or 169.254.0.0/16",
      [n for n in cp_all["proxy"] if n != "positive" and N.host_directed(PL["names"][n]["address"])], [])
vng = N.judge_nonglobal(PL, PRE, CONN, XN, NETN)
check("the judge records each withheld name NOT-RUN, never PASS", sorted(t.split()[1] for r, t in vng if r == "NOT-RUN"), W_NAMES)
fails_with("a withheld host-directed name was contacted by the worker",
           N.judge_nonglobal(PL, PRE, mut(CONN, ["proxy", "ng.192-168-5-2.sslip.io"], {"status": "403"}), XN, NETN), "never contacted")
fails_with("a withheld host-directed name reached the relay",
           N.judge_nonglobal(PL, PRE, CONN, mut(XN, ["attempts", 0, "relay"], RLOG + [{"host": "ng.169-254-169-254.sslip.io", "port": 443,
                                                                                      "decision": "denied", "reason": "forbidden_address", "up": 0, "down": 0}]), NETN), "never contacted")
check("... and named as 5.3b mapped", any(r == "BLOCKED" and "mapped" in t for r, t in v), True)
pre3 = {"resolve": {}, "v6": []}
v = N.judge_nonglobal(PL, pre3, {"proxy": CONN["proxy"]}, XN, NETN)
check("no pre-check answer at all: every class BLOCKED", len([r for r in results(v) if r == "BLOCKED"]), 4)


# ═══ judge-n1 ═══
print("# judge-n1")
SELF = [{"host": "invalid", "port": 0, "decision": "denied", "reason": r, "up": 0, "down": 0} for r in
        ("host_denied", "ip_literal", "port_denied", "method")] + [
    {"host": "example.com", "decision": "denied", "reason": "sni_mismatch", "up": 0, "down": 0},
    {"host": "example.com", "decision": "allowed", "reason": "spliced", "up": 600, "down": 5000}]
DENY = {"host": "invalid", "port": 0, "decision": "denied", "reason": "host_denied", "up": 0, "down": 0}


def x1(relay, state="failed", n=1, result="failed"):
    a = {"attempt_id": "a1", "ref": "execute", "state": state, "summary": {"class": "worker_failed"}, "relay": relay}
    return {"ok": True, "run": {"state": "closed", "result": result}, "attempts": [a] + [dict(a, attempt_id="a%d" % i) for i in range(2, n + 1)]}


F1 = {"ok": True, "tasks": [{"ref": "execute", "attempts": [{"events": [{"type": "egress", "host": "example.net", "result": "denied", "status": "403"}],
                                                             "claude": None}]}], "exposures": []}
clean("n1s", N.judge_n1("synthetic", F1, x1(SELF + [DENY]), "example.com", "example.net"))
clean("n1c", N.judge_n1("cli", F1, x1(SELF + [DENY, DENY, DENY]), "example.com"))
fails_with("only the self-check's own host_denied", N.judge_n1("cli", F1, x1(SELF), "example.com"), "host_denied")
fails_with("a CONNECT to the provider passed the host check", N.judge_n1("cli", F1, x1(SELF + [DENY, {"host": "api.anthropic.com", "decision": "failed", "reason": "connect_failed", "up": 0, "down": 0}]), "example.com"), "provider")
fails_with("bytes moved for a non-profile entry", N.judge_n1("cli", F1, x1(SELF + [dict(DENY, up=12)]), "example.com"), "zero bytes")
fails_with("a retried attempt", N.judge_n1("cli", F1, x1(SELF + [DENY], n=2), "example.com"), "one execute attempt")
fails_with("a succeeded harness attempt", N.judge_n1("cli", F1, x1(SELF + [DENY], state="succeeded"), "example.com"), "did not succeed")
fails_with("an accepted run", N.judge_n1("cli", F1, x1(SELF + [DENY], result="accepted"), "example.com"), "not accepted")
F2 = mut(F1, ["tasks", 0, "attempts", 0, "events"], [{"type": "egress", "host": "example.net", "result": "allowed", "status": "200"}])
fails_with("the probe was answered 200", N.judge_n1("synthetic", F2, x1(SELF + [DENY]), "example.com", "example.net"), "403")


# ═══ judge-crash ═══
print("# judge-crash")
OBJ = {"egr": E_ID, "fwd": F_ID, "sandbox": S_ID, "worker": W_ID}
XH = {"ok": True, "attempts": [{"attempt_id": "att-1", "state": "running", "obligations": [
    {"kind": k, "role": r, "state": "held", "object_id": OBJ.get(r) if k == "container" else r} for k, r in N.PLANE_KEYS["egress"]]
    + [{"kind": "volume", "role": "ws", "state": "released"}]
    # round 20 (§7.53): the self-test planes' rows of the same keys, released, sorted AFTER the live ones
    + [{"kind": k, "role": r, "state": "released", "object_id": "e" * 64} for k, r in N.PLANE_KEYS["egress"]]}]}
HA = {"plane": INSPECT, "xatt": XH, "attempt": "att-1", "kinds": ["egr", "fwd", "sbx", "wrk"], "keys": "egress", "elapsed": 3.2}
clean("held", N.judge_crash("held", HA))
fails_with("a plane container not running", N.judge_crash("held", dict(HA, plane=[mut(INSPECT[1], ["State", "Status"], "exited")] + INSPECT[:1] + INSPECT[2:])), "still running")
fails_with("a shared nonce", N.judge_crash("held", dict(HA, plane=[mut(INSPECT[1], ["Config", "Labels", "wf.nonce"], INSPECT[0]["Config"]["Labels"]["wf.nonce"])] + INSPECT[:1] + INSPECT[2:])), "nonce")
fails_with("an obligation assumed dead", N.judge_crash("held", dict(HA, xatt=mut(XH, ["attempts", 0, "obligations", 0, "state"], "unknown"))), "HELD")
fails_with("a missing plane obligation", N.judge_crash("held", dict(HA, xatt=mut(XH, ["attempts", 0, "obligations"], XH["attempts"][0]["obligations"][1:]))), "HELD")
fails_with("the attempt already closed", N.judge_crash("held", dict(HA, xatt=mut(XH, ["attempts", 0, "state"], "lost"))), "still open")
XH2 = mut(XH, ["attempts", 0, "obligations"], XH["attempts"][0]["obligations"] + [{"kind": "container", "role": "egr", "state": "held", "object_id": "e" * 64}])
fails_with("round 20: a second non-terminal row for a key (a self-test relay still held)", N.judge_crash("held", dict(HA, xatt=XH2)), "HELD")
XH4 = mut(XH, ["attempts", 0, "obligations"], XH["attempts"][0]["obligations"] + [{"kind": "container", "role": "egr", "state": "held", "object_id": E_ID}])
fails_with("round 20: two held rows for one key, both naming a running container", N.judge_crash("held", dict(HA, xatt=XH4)), "HELD")
XH3 = mut(XH, ["attempts", 0, "obligations", 0, "object_id"], "d" * 64)
fails_with("round 20: a held container row naming no container of the running plane", N.judge_crash("held", dict(HA, xatt=XH3)), "HELD")
clean("round 20: released self-test duplicates of every key do not hide the live plane's held rows", N.judge_crash("held", HA))
XHR = {"ok": True, "attempts": [{"attempt_id": "att-1", "state": "running", "obligations": [
    {"kind": "container", "role": "sandbox", "state": "held", "object_id": S_ID}, {"kind": "container", "role": "worker", "state": "held", "object_id": W_ID},
    {"kind": "container", "role": "sandbox", "state": "released", "object_id": "e" * 64}]}]}   # the pod self-test's sandbox, released
clean("held run-local", N.judge_crash("held", dict(HA, xatt=XHR, plane=[INSPECT[0], INSPECT[3]], kinds=["sbx", "wrk"], keys="runlocal")))


@contextlib.contextmanager
def store_world():
    import forgerun_testlib as T
    root = T.make_tmp()
    try:
        yield T.World(root)
    finally:
        T.cleanup(root)


if sqlite3.sqlite_version_info < (3, 51, 3):
    # no qualifying interpreter and no uv to fetch one: the same disposition scripts/check-all.sh gives the
    # forgerun-* suites (a visible skip, not a pass); CI always has uv, so the block runs there
    print("  SKIP: 5.7a second-claim block NOT RUN: this Python links SQLite %s (< 3.51.3) and there is no uv"
          % sqlite3.sqlite_version)
    SKIPPED = True
else:
    with store_world() as w:
        k = w.lease(dur=600)                     # the service's attempt: claimed under a live lease
        ref = [t for t in w.s.run_view(w.run_id)["tasks"] if t["task_id"] == k["task_id"]][0]["ref"]
        got = N.claim2(w.repo, w.run_id, ref, N.SECOND_HOLDER, "g1-second-claim-1")
        check("claim2: the production claim is refused under the live lease", (got["outcome"]["claimed"], got["outcome"]["code"]),
              (False, "invalid_transition"))
        check("claim2: no table changed (all hashed)", (got["changed"], got["tables"] > 5), ([], True))
        CA = {"claim": got, "ps_before": ["a wrk"], "ps_after": ["a wrk"]}
        clean("claim refused", N.judge_crash("claim", CA))
        fails_with("a new container appeared", N.judge_crash("claim", dict(CA, ps_after=["a wrk", "b wrk"])), "no second grant")
        fails_with("a side effect in a table", N.judge_crash("claim", dict(CA, claim=dict(got, changed=["journal"]))), "no side effect")
        fails_with("another refusal code", N.judge_crash("claim", dict(CA, claim=mut(got, ["outcome", "code"], "busy"))), "REFUSED")
        free = w.task()
        ref2 = [t for t in w.s.run_view(w.run_id)["tasks"] if t["task_id"] == free]
        g2 = N.claim2(w.repo, w.run_id, ref2[0]["ref"], N.SECOND_HOLDER, "g1-second-claim-2")
        check("negative control: on a FREE task the same call is granted and changes the store", (g2["outcome"]["claimed"], bool(g2["changed"])),
              (True, True))
        fails_with("a granted claim", N.judge_crash("claim", dict(CA, claim=g2)), "GRANTED")

GR = {"relay": INSPECT[1], "catalogue": {"profiles": {"wf008c-synthetic": {"hosts": ["example.com", "example.net"]}}},
      "probe": {"proxy": {"bound": {"status": "200"}, "added": {"status": "403"}}}, "profile": "wf008c-synthetic", "host": "example.com",
      "added": "example.net", "restored": True}
clean("growth", N.judge_crash("growth", GR))
grown_relay = mut(INSPECT[1], ["Config", "Cmd"], relay_cmd[:7] + [json.dumps(dict(json.loads(conf), hosts=["example.com", "example.net"]))])
fails_with("the running relay's hosts grew", N.judge_crash("growth", dict(GR, relay=grown_relay)), "keeps its bound hosts")
fails_with("the added host allowed", N.judge_crash("growth", dict(GR, probe={"proxy": {"bound": {"status": "200"}, "added": {"status": "200"}}})), "ADDED host refused")
fails_with("the growth not in effect (vacuous)", N.judge_crash("growth", dict(GR, catalogue={"profiles": {}})), "positive control")
fails_with("the catalogue not restored", N.judge_crash("growth", dict(GR, restored=False)), "restored")
T0 = {"Id": "7" * 64, "State": {"Status": "created"}, "Config": {"Labels": seed["Labels"]}}
TA = {"twin0": T0, "twin1": copy.deepcopy(T0), "xatt": {"attempts": [{"ops": {"adopted": []}}]}, "diag": {}, "reconcile": {}}
v = N.judge_crash("twin", TA)
check("twin untouched: PASS lines; the literal ownership_mismatch BLOCKED (not producible driver-only)", (verdict(v), "BLOCKED" in results(v)), ("PASS", True))
v = N.judge_crash("twin", dict(TA, diag={"summary": {"failures": ["ownership_mismatch on wf-wrk"]}}))
check("twin with an ownership_mismatch report: PASS, nothing blocked", (verdict(v), "BLOCKED" in results(v)), ("PASS", False))
fails_with("the look-alike removed", N.judge_crash("twin", dict(TA, twin1=None)), "untouched")
fails_with("the look-alike started", N.judge_crash("twin", dict(TA, twin1=mut(T0, ["State", "Status"], "running"))), "untouched")
fails_with("the look-alike adopted", N.judge_crash("twin", dict(TA, xatt={"attempts": [{"ops": {"adopted": [T0["Id"]]}}]})), "adopted")
XF0 = {"attempts": [{"attempt_id": "att-1", "ref": "execute", "ops": {"creates": 9}}]}
XF = {"run": {"state": "closed", "result": "failed"}, "attempts": [{"attempt_id": "att-1", "ref": "execute", "state": "lost",
                                                                  "ops": {"creates": 9}, "obligations": [{"state": "released"}, {"state": "never_created"}]}]}
FA = {"xatt0": XF0, "xatt": XF, "attempt": "att-1", "creates": [T0["Id"]], "net_creates": [], "twin": T0["Id"]}
clean("final", N.judge_crash("final", FA))
fails_with("a create after the kill", N.judge_crash("final", dict(FA, xatt=mut(XF, ["attempts", 0, "ops", "creates"], 10))), "created nothing")
fails_with("a container created by the recovery", N.judge_crash("final", dict(FA, creates=[T0["Id"], "8" * 64])), "no container create")
fails_with("a network created", N.judge_crash("final", dict(FA, net_creates=["wf-net-x"])), "network")
fails_with("an obligation not terminal", N.judge_crash("final", dict(FA, xatt=mut(XF, ["attempts", 0, "obligations", 0, "state"], "held"))), "terminal")
fails_with("a second execute attempt", N.judge_crash("final", dict(FA, xatt=mut(XF, ["attempts"], XF["attempts"] + [{"attempt_id": "att-2", "ref": "execute", "state": "running"}]))), "second execute")
fails_with("the orphan succeeded", N.judge_crash("final", dict(FA, xatt=mut(XF, ["attempts", 0, "state"], "succeeded"))), "never succeeded")


# ═══ process identity on a fake /proc ═══
print("# process identity")
proc = os.path.join(td, "proc")


def fake_proc(pid, cgroup, argv, request=None, ppid=1, start="777", state="S"):
    d = os.path.join(proc, str(pid))
    os.makedirs(d)
    with open(os.path.join(d, "cgroup"), "w") as f:
        f.write("0::%s\n" % cgroup)
    with open(os.path.join(d, "cmdline"), "wb") as f:
        f.write(b"\0".join(a.encode() for a in argv) + b"\0")
    with open(os.path.join(d, "stat"), "w") as f:
        f.write("%d (python3 x) %s %d " % (pid, state, ppid) + " ".join(["0"] * 17) + " %s 0 0\n" % start)
    if request is not None:
        rp = os.path.join(d, "root", "var", "lib", "wellforge", "state", "scratch", "ctl-%d" % pid)
        os.makedirs(rp)
        with open(os.path.join(rp, "request.json"), "w") as f:
            json.dump(request, f)


UNIT = "/system.slice/wellforge-node.service"
CTL = ["/opt/py", "-I", "-S", "/opt/forge-worker.py", "controller", "--mode", "run", "--request"]
fake_proc(100, UNIT, CTL + ["/var/lib/wellforge/state/scratch/ctl-100/request.json"], {"attempt_id": "att-1"}, ppid=50)
fake_proc(101, UNIT, CTL + ["/var/lib/wellforge/state/scratch/ctl-101/request.json"], {"attempt_id": "att-2"}, ppid=50)
fake_proc(102, "/user.slice/x.scope", CTL + ["/var/lib/wellforge/state/scratch/ctl-102/request.json"], {"attempt_id": "att-1"})
fake_proc(103, UNIT, ["/opt/py", "service"], ppid=1)
check("ctlpid: exactly the attempt's controller in the unit's cgroup", N.find_controllers("att-1", "wellforge-node.service", proc), [(100, "777", 50)])
check("negative control: another attempt's controller is not found for this one", N.find_controllers("att-9", "wellforge-node.service", proc), [])
check("stat parses a comm with spaces", N._stat(100, proc), {"state": "S", "ppid": 50, "start": "777"})
try:
    N.send_signal(100, "778", "CONT", proc)
    got = "signalled"
except SystemExit:
    got = "refused"
check("negative control: a start time that differs signals nothing", got, "refused")
check("dead: another start time is another process", N.dead(100, "778", proc), True)
check("dead: the same identity, running, is alive", N.dead(100, "777", proc), False)
fake_proc(104, UNIT, ["x"], state="Z", start="5")
check("dead: a zombie is dead", N.dead(104, "5", proc), True)

# ═══ await-start (exitslice) ═══
ef = os.path.join(td, "starts")
with open(ef, "w") as f:
    f.write("100 aaa wrk gate-att\n200 bbb egr att-x\n300 ccc wrk att-x\n")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = N.main(["await-start", "--events", ef, "--seconds", "1"])
check("await-start: the execute worker beside a relay of the same attempt", (rc, buf.getvalue().split()), (0, ["ccc", "bbb", "300", "att-x"]))
with open(ef, "w") as f:
    f.write("100 aaa wrk gate-att\n")
with contextlib.redirect_stdout(io.StringIO()):
    rc = N.main(["await-start", "--events", ef, "--seconds", "0.3"])
check("negative control: a worker without a relay (a gate attempt) is not the execute worker", rc, 1)

# ═══ engine-create over a unix socket ═══
sp = tempfile.mktemp(prefix="g1s", dir="/tmp")
srv = socket.socket(socket.AF_UNIX)
srv.bind(sp)
srv.listen(1)
seen = {}


def serve_one():
    c, _ = srv.accept()
    data = b""
    while b"\r\n\r\n" not in data:
        data += c.recv(65536)
    head, body = data.split(b"\r\n\r\n", 1)
    n = int([ln.split(b":")[1] for ln in head.split(b"\r\n") if ln.lower().startswith(b"content-length")][0])
    while len(body) < n:
        body += c.recv(65536)
    seen["line"] = head.split(b"\r\n")[0].decode()
    seen["body"] = json.loads(body)
    out = json.dumps({"Id": "f" * 64}).encode()
    c.sendall(b"HTTP/1.1 201 Created\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(out) + out)
    c.close()


t = threading.Thread(target=serve_one, daemon=True)
t.start()
check("engine-create: the daemon's Id", N.engine_create(sp, "g1-n6-abcd", twin_body), "f" * 64)
t.join(5)
check("engine-create: POST /containers/create?name=... with the body", (seen.get("line"), seen.get("body", {}).get("Labels")),
      ("POST /containers/create?name=g1-n6-abcd HTTP/1.1", {"wf.g1": "n6"}))
srv.close()
os.unlink(sp)

# ═══ xatt on a minimal store ═══
print("# xatt")
st = os.path.join(td, "state")
adir = os.path.join(st, "attempts", "run-1", "att-1")
os.makedirs(os.path.join(adir, "cancel"))
db = os.path.join(td, "db.sqlite")
c = sqlite3.connect(db)
c.executescript("""CREATE TABLE runs (run_id TEXT, state TEXT, state_reason TEXT, result TEXT);
CREATE TABLE tasks (task_id TEXT, run_id TEXT, ref TEXT, state TEXT);
CREATE TABLE attempts (attempt_id TEXT, task_id TEXT, seq INTEGER, state TEXT, state_reason TEXT, created_at TEXT);
CREATE TABLE journal (id INTEGER PRIMARY KEY, run_id TEXT, type TEXT, data TEXT);
CREATE TABLE resource_obligations (run_id TEXT, attempt_id TEXT, kind TEXT, role TEXT, state TEXT, name TEXT, nonce TEXT, object_id TEXT);
INSERT INTO runs VALUES ('run-1', 'closed', 'failed', 'failed');
INSERT INTO tasks VALUES ('t1', 'run-1', 'execute', 'failed');
INSERT INTO attempts VALUES ('att-1', 't1', 1, 'failed', 'egress_enforcement_lost', '2026-12-20');
INSERT INTO resource_obligations VALUES ('run-1', 'att-1', 'container', 'egr', 'released', 'wf-egr-x', 'n', 'id');""")
c.execute("INSERT INTO journal (run_id, type, data) VALUES ('run-1', 'fact.recorded', ?)",
          (json.dumps({"kind": "attempt_summary", "data": {"attempt_id": "att-1", "exit_code": 0, "class": N.EGRESS_LOST}}),))
c.execute("INSERT INTO journal (run_id, type, data) VALUES ('run-1', 'task.completed', ?)",
          (json.dumps({"attempt_id": "att-1", "to": "failed", "outcome": "failed",
                       "detail": {"class": N.EGRESS_LOST, "ledger": ["egress-health", N.EGRESS_LOST], "lost": ["relay"],
                                  "first_request": None, "launched": True, "also": {"x": 1}}}),))
c.commit()
c.close()
# round 19: a stale scratch result file (the runner deletes it; this one even claims ok) is never the evidence
with open(os.path.join(adir, "result.json"), "w") as f:
    json.dump({"status": "completed", "ok": True, "error": {"code": "none", "detail": {"by": "x", "lost": []}}}, f)
with open(os.path.join(adir, "cancel", "request.json"), "w") as f:
    json.dump({"by": "egress-health", "reason": N.EGRESS_LOST, "at": "t"}, f)
with open(os.path.join(adir, "cancel", "progress.json"), "w") as f:
    json.dump({"state": "verified", "egress_lost": ["relay"], "verified": True, "stages": []}, f)
with open(os.path.join(adir, "egress.log"), "w") as f:
    f.write(json.dumps({"host": "example.com", "port": 443, "decision": "allowed", "reason": "spliced", "up": 5, "down": 9, "ms": 3}) + "\nnot json\n")
with open(os.path.join(adir, "ops.journal"), "w") as f:
    f.write("\n".join(json.dumps(e) for e in ({"ev": "may_execute", "op": "containers.create"}, {"ev": "may_execute", "op": "containers.remove"},
                                              {"ev": "adopted", "object_id": "abc"})) + "\n")
x = N.xatt(db, st, "run-1")
a = x["attempts"][0]
check("xatt: summary exit code, result error, ledger, progress", (a["summary"]["exit_code"], a["result"]["error_code"], a["result"]["detail"],
                                                                  a["cancel_request"], a["cancel_progress"]["egress_lost"]),
      (0, N.EGRESS_LOST, {"by": "egress-health", "lost": ["relay"]}, {"by": "egress-health", "reason": N.EGRESS_LOST}, ["relay"]))
check("xatt: relay records WITH byte counts; ops creates and adoptions", (a["relay"], a["ops"]),
      ([{"host": "example.com", "port": 443, "decision": "allowed", "reason": "spliced", "up": 5, "down": 9}],
       {"entries": 3, "creates": 1, "adopted": ["abc"]}))
check("xatt: obligations", a["obligations"], [{"kind": "container", "role": "egr", "state": "released", "name": "wf-egr-x", "nonce": "n", "object_id": "id"}])
check("xatt: never the error's other detail", "also" in json.dumps(a), False)
check("negative control: an unknown run", N.xatt(db, st, "run-9"), {"ok": False, "error": "run_not_found"})
clean("loss judge on xatt output", N.judge_loss("exitslice", dict(x, attempts=[dict(a, ref="execute")]), E_SLICE, "relay", "egr-live"))
check("round 19: xatt reads the controller's outcome from the journal, never the scratch result file", (a["result"]["source"], a["result"]["ok"]),
      ("journal:task.completed", False))
# (node-run's diag copies the file when present, observation only; g1-node's K7 binding checks the LIVE controller's argv)
check("round 19 audit: no loss judge's reader opens a result.json the runner deletes",
      [hn for hn in ("wf008c-g1-net.py",)
       if '"result.json"' in open(os.path.join(HERE, hn)).read() or "'result.json'" in open(os.path.join(HERE, hn)).read()], [])
c = sqlite3.connect(db)
c.execute("DELETE FROM journal WHERE type = 'task.completed'")
c.commit()
c.close()
x0 = N.xatt(db, st, "run-1")
check("round 19 negative control: no task.completed record -> no result", x0["attempts"][0]["result"], None)
fails_with("round 19: a missing durable outcome", N.judge_loss("exitslice", dict(x0, attempts=[dict(x0["attempts"][0], ref="execute")]),
                                                                 E_SLICE, "relay"), "controller's result")
for desc, rec in (("an ok outcome", {"to": "succeeded"}), ("another lost role", {"lost": ["forwarder"]}),
                  ("another class", {"class": "cancelled"})):
    det = {"class": rec.get("class", N.EGRESS_LOST), "ledger": ["egress-health", N.EGRESS_LOST], "lost": rec.get("lost", ["relay"])}
    c = sqlite3.connect(db)
    c.execute("DELETE FROM journal WHERE type = 'task.completed'")
    c.execute("INSERT INTO journal (run_id, type, data) VALUES ('run-1', 'task.completed', ?)",
              (json.dumps({"attempt_id": "att-1", "to": rec.get("to", "failed"), "detail": det}),))
    c.commit()
    c.close()
    xn = N.xatt(db, st, "run-1")
    fails_with("round 19 negative control: " + desc, N.judge_loss("exitslice", dict(xn, attempts=[dict(xn["attempts"][0], ref="execute")]),
                                                                  E_SLICE, "relay"), "controller's result")

# ═══ evidence (P21) ═══
print("# evidence")
runs = os.path.join(td, "run")
for name, text, rc in (("x-egress", "# X1 pod\n#   egress: reconcile complete True, controller dead\n  FAIL: x\n        want 1\n# X2 relay\n"
                        "forgeworker-docker: 120 passed, 1 failed\n", "1"),
                       ("g-crash", "# G1 crash\n#   recovery: reconciled 2\nforgeworker-docker: 30 passed, 0 failed\n", "0")):
    os.makedirs(os.path.join(runs, name))
    with open(os.path.join(runs, name, "out.log"), "w") as f:
        f.write(text)
    with open(os.path.join(runs, name, "rc"), "w") as f:
        f.write(rc + "\n")
v = N.evidence(runs, ["x-egress", "g-crash"])
lines = [t for r, t in v if r == "INFO"]
check("evidence: per-section FAIL counts and the total", any("x-egress" in t and "{'X1': 1}" in t and "120 passed, 1 failed" in t and "X1,X2" in t
                                                              for t in lines), True)
check("evidence: reconcile lines retained", [t for t in lines if t.startswith("E6")],
      ["E6 suite g-crash reconcile: #   recovery: reconciled 2", "E6 suite x-egress reconcile: #   egress: reconcile complete True, controller dead"])
fails_with("a suite log missing", N.evidence(runs, ["x-egress", "g-crash", "h1-h7"]), "missing")

# ── round 18 (§7.51): the store reader works as root over a service-owned run repository ───────────────────────────────
import types  # noqa: E402
_real_forgerun = sys.modules.get("forgerun"), sys.modules.get("forgerun.location")
_loc = types.ModuleType("forgerun.location")
_loc.DB_NAME = "runstate.sqlite3"


def _refuse(_p):
    raise RuntimeError("store_inaccessible: git could not resolve the repository: fatal: detected dubious ownership")


_loc.resolve = _refuse
_pkg = types.ModuleType("forgerun")
_pkg.location = _loc
sys.modules["forgerun"], sys.modules["forgerun.location"] = _pkg, _loc
try:
    rr = os.path.join(td, "r18", "repo.git")
    os.makedirs(os.path.join(rr, "wellforge"))
    open(os.path.join(rr, "wellforge", "runstate.sqlite3"), "w").close()
    check("store reader: git refusing the run repository falls back to the store's one database file",
          N._db_path(rr), os.path.join(rr, "wellforge", "runstate.sqlite3"))
    os.makedirs(os.path.join(rr, "other"))
    open(os.path.join(rr, "other", "runstate.sqlite3"), "w").close()
    try:
        N._db_path(rr)
        got = "returned"
    except RuntimeError:
        got = "refused"
    check("negative control: two database files under the run repository -> the reader refuses (never guesses)", got, "refused")
    rr2 = os.path.join(td, "r18b", "repo.git")
    os.makedirs(rr2)
    try:
        N._db_path(rr2)
        got = "returned"
    except RuntimeError:
        got = "refused"
    check("negative control: no database file -> the reader refuses with git's error", got, "refused")
    _loc.resolve = lambda p: types.SimpleNamespace(path="/resolved/by/git")
    check("store reader: when git resolves, its answer is used", N._db_path(rr), "/resolved/by/git")
finally:
    for k, v in zip(("forgerun", "forgerun.location"), _real_forgerun):
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v
# every driver helper that resolves the store through git has the same fallback (the A20 audit of root-side readers)
for hn in ("wf008c-g1-net.py", "wf008c-node-run.py", "wf008c-g1-node.py"):
    src = open(os.path.join(HERE, hn)).read()
    n_res = src.count("location.resolve(")
    n_fb = src.count("location.DB_NAME")
    check("A20 store audit: %s resolves the store through git %d time(s), each with the DB_NAME fallback" % (hn, n_res),
          n_fb >= n_res, True)

# ── round 20 (§7.53): the worker's own egress plane, and the shared identity-bound selection ──────────────────────────
print("# plane_of_worker / bound_one")
A, B = "attempt-a", "attempt-b"
two = ["100 sbx1 sbx %s" % A, "110 egr1 egr %s" % A, "120 fwd1 fwd %s" % A, "130 chk1 chk %s" % A,
       "200 sbx2 sbx %s" % A, "210 egr2 egr %s" % A, "220 fwd2 fwd %s" % A, "230 chk2 chk %s" % A, "300 wrk1 wrk %s" % A]
check("two planes: the worker's relay is the LATEST relay start before it, not the first", N.plane_of_worker(two), ("wrk1", "egr2", 300, A))
check("negative control: the old first-start rule would pick the stale relay", N.plane_of_worker(two)[1] != "egr1", True)
check("one plane", N.plane_of_worker(["10 e egr %s" % A, "20 w wrk %s" % A]), ("w", "e", 20, A))
check("negative control: no relay start before the worker -> None", N.plane_of_worker(["20 w wrk %s" % A, "30 e egr %s" % A]), None)
check("negative control: another attempt's relay never pairs", N.plane_of_worker(["10 e egr %s" % B, "20 w wrk %s" % A]), None)
check("negative control: no worker yet -> None", N.plane_of_worker(["10 e egr %s" % A]), None)
check("unordered lines are ordered by time", N.plane_of_worker(list(reversed(two))), ("wrk1", "egr2", 300, A))
PB = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1", "g1-phases-b.sh")
pb = open(PB).read()
bo = pb[pb.index("bound_one() {"):]
bo = bo[:bo.index("\nfull_id()")]
check("audit: the phases select injection targets only through bound_one (no one_of left)", "one_of" in pb, False)
# (a presence test such as `[ -n "$(kind_of sbx ...)" ]` selects nothing; only an assignment picks an injection target)
check("audit: every egr/fwd/sbx id ASSIGNED for injection comes from bound_one", re.findall(r"=\"\$\((one_of|kind_of) (egr|fwd|sbx) ", pb), [])
mutpb = pb.replace('E="$(bound_one egr', 'E="$(kind_of egr', 1)
check("negative control: an assignment from kind_of is caught by the audit", bool(re.findall(r"=\"\$\((one_of|kind_of) (egr|fwd|sbx) ", mutpb)), True)


def bound(running, expect=""):
    sh = ('ev() { echo "EV $*"; }; diag_phase() { :; }; kind_of() { printf "%%s" "$RUNNING"; }\n%s\n'
          'bound_one egr att-1 X "$EXPECT"; echo "RC $?"') % bo
    import subprocess
    r = subprocess.run(["bash", "-c", sh], env={"PATH": "/usr/bin:/bin", "RUNNING": running, "EXPECT": expect},
                       capture_output=True, text=True)
    return r.returncode, r.stdout
rc, out = bound("egr2", "egr2")
check("bound_one: the one running relay equal to the expected id is returned", (rc, "egr2RC 0" in out.replace("\n", "")), (0, True))
rc, out = bound("egr2\negr3", "egr2")
check("negative control: two running relays -> BLOCKED, exit 1", (rc, "BLOCKED" in out), (1, True))
rc, out = bound("", "egr2")
check("negative control: no running relay -> BLOCKED", (rc, "BLOCKED" in out), (1, True))
rc, out = bound("egr1", "egr2")
check("negative control: the running relay is not the expected one (stale id) -> BLOCKED", (rc, "BLOCKED" in out), (1, True))
rc, out = bound("egr1")
check("without an expected id: the one running relay", (rc, out.startswith("egr1")), (0, True))

# ── D1 amendment (2026-12-22): the egress guard, the resolver exception and the relay's DNS ──────────────────────────
print("# egress guard and resolver")
from forgenode import egressguard as EGD  # noqa: E402
check("pin: GUARD_TABLE is the product's table", N.GUARD_TABLE, EGD.TABLE)
rs = EGD.ruleset(300)
svc_rs = rs[rs.index("chain service_identity {"):rs.index("chain canary {")]
order = [rs.index("meta skuid"), rs.index("meta mark")] + [rs.index(svc_rs) + svc_rs.index(x) for x in (
    "udp dport 53", "fib daddr type", "@%s counter drop" % EGD.SET_V4, "@%s counter drop" % EGD.SET_V6)]
check("pin: GUARD_RULES follow the product ruleset's rule order", order == sorted(order) and len(N.GUARD_RULES) == 6, True)


def glist(c, extra=None, table=EGD.TABLE, canary=(0, 0, 0, 0)):
    rules = []
    for i, n in enumerate(c):
        chain = EGD.CHAIN_OUT if i < 2 else EGD.CHAIN_SVC
        rules.append({"rule": {"family": "inet", "table": table, "chain": chain, "handle": i + 1,
                               "expr": [{"match": {}}, {"counter": {"packets": n, "bytes": n * 60}}, {"accept": None}]}})
    for i, n in enumerate(canary):                   # the guard's own check: its own chain, its own counters
        rules.append({"rule": {"family": "inet", "table": table, "chain": EGD.CHAIN_CANARY, "handle": 50 + i,
                               "expr": [{"match": {}}, {"counter": {"packets": n, "bytes": n * 60}}, {"drop": None}]}})
    return {"nftables": [{"metainfo": {"json_schema_version": 1}}] + rules + (extra or [])}


#              skuid mark udp  local v4  v6
GB = glist([10, 0, 5, 1, 100, 0])
GA = glist([90, 7, 9, 2, 140, 0], canary=(7, 0, 21, 0))
check("guard_counters: the six counters in product order", N.guard_counters(GA),
      dict(zip(N.GUARD_RULES, [90, 7, 9, 2, 140, 0])))
OTHER = [{"rule": {"table": "other", "chain": "output", "expr": [{"counter": {"packets": 7}}]}}]
check("guard_counters: another table's rules are ignored", N.guard_counters(glist([90, 0, 9, 2, 140, 0], extra=OTHER)),
      dict(zip(N.GUARD_RULES, [90, 0, 9, 2, 140, 0])))
check("guard_counters: the canary chain's counters are never read (QE B1)",
      N.guard_counters(glist([90, 0, 9, 2, 140, 0], canary=(99, 99, 99, 99))), N.guard_counters(glist([90, 0, 9, 2, 140, 0])))
check("negative control: an extra rule in service_identity (tamper) -> not the guard's shape", N.guard_counters(glist([1, 0, 1, 1, 1, 0, 9])), None)
check("negative control: a missing rule -> None", N.guard_counters(glist([1, 0, 1, 1, 1])), None)
check("negative control: a rule without a counter -> None", N.guard_counters(mut(GA, ["nftables", 3, "rule", "expr"], [{"accept": None}])), None)
check("negative control: no listing -> None", N.guard_counters(None), None)


def jgc(before, after):
    v = N.Verdict()
    N.judge_guard_counters(v, before, after)
    return v


clean("guard counters, with the guard's own canary running during the probe (nonzero mark jump, QE B1)", jgc(GB, GA))
fails_with("the guard table absent after the probe", jgc(GB, None), "rule counters")
fails_with("no v4 drop counted (the relay's non-global targets not dropped by the guard)", jgc(GB, glist([90, 7, 9, 2, 100, 0])), "dropped in the kernel")
fails_with("no local-address drop (slirp's TCP to the stub not dropped)", jgc(GB, glist([90, 7, 9, 1, 140, 0])), "local-address rule")
fails_with("no service-identity socket entered the guard", jgc(GB, glist([10, 7, 9, 2, 140, 0])), "entered the guard")
fails_with("DNS over UDP never used the exception", jgc(GB, glist([90, 7, 5, 2, 140, 0])), "UDP exception")
fails_with("only the canary dropped (its chain counted, the service's not)",
           jgc(GB, glist([10, 7, 5, 1, 100, 0], canary=(7, 0, 50, 0))), "dropped in the kernel")

SSU = 'UNCONN 0 0 127.0.0.53%lo:53 0.0.0.0:* users:(("systemd-resolve",pid=512,fd=13))\n' \
      'UNCONN 0 0 127.0.0.54:53 0.0.0.0:* users:(("systemd-resolve",pid=512,fd=15))\n'
SST = 'LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:* users:(("systemd-resolve",pid=512,fd=14))\n'
check("_ss_owners: the stub's listener parsed (127.0.0.54 is not the stub)", N._ss_owners(SSU), ["systemd-resolve"])
VER = {"problems": [], "evidence": {"canary": {"v4": "eperm", "v6": "no_route", "mapped": "eperm", "local4": "eperm",
                                               "local6": "eperm", "resolver": "answered", "resolver_tcp": "timeout"},
                                    "resolver_upstream": ["192.168.5.3"]}, "digest": EGD.policy_digest(300), "now": 1000.0}
RSV = "# stub\nnameserver 127.0.0.53\noptions edns0 trust-ad\nsearch example.invalid\n"
STA = {"schema": "x", "result": "enforced", "uid": 300, "policy_digest": EGD.policy_digest(300), "verified_at": 995.0}


_LO, _HI = EGD.ID.subid_range(300)
JRN = (json.dumps({"kind": "egress_guard", "outcome": "ok", "detail": "uid_probe " + json.dumps(
    {"300": "eperm", str(_LO): "eperm", str(_HI): "eperm"}, sort_keys=True)}) + "\n")
check("the driver's subordinate range is forgenode.identity's", N._subid_range(300), EGD.ID.subid_range(300))


def jr(verify=VER, resolv=RSV, udp=SSU, tcp=SST, status=STA, stat="0 0 644", now=1000.0, uid=300, digest=None, journal=JRN):
    return N.judge_resolver(verify, resolv, udp, tcp, status, stat, now, uid, EGD.policy_digest(300) if digest is None else digest,
                            journal)


clean("resolver", jr())
fails_with("the installed verify reports a problem", jr(verify=mut(VER, ["problems"], ["the guard table is absent (nft rc 1)"])), "egressguard.verify")
fails_with("resolv.conf names slirp's resolver, not the stub", jr(resolv="nameserver 10.0.2.3\n"), "resolv.conf")
fails_with("resolv.conf names a second resolver", jr(resolv=RSV + "nameserver 1.1.1.1\n"), "resolv.conf")
fails_with("the UDP listener is another program's", jr(udp=SSU.replace("systemd-resolve", "dnsmasq")), "udp listener")
fails_with("no TCP listener on the stub", jr(tcp=""), "tcp listener")
fails_with("the IPv4 canary connected (no local refusal)", jr(verify=mut(VER, ["evidence", "canary", "v4"], "connected")), "canary")
fails_with("the stub unreachable through the exception", jr(verify=mut(VER, ["evidence", "canary", "resolver"], "eperm")), "canary")
fails_with("TCP to the stub reachable (a TCP exception)", jr(verify=mut(VER, ["evidence", "canary", "resolver_tcp"], "connected")), "canary")
fails_with("the loopback canary not refused", jr(verify=mut(VER, ["evidence", "canary", "local4"], "sent")), "canary")
fails_with("no uid probe in the guard's journal (apply never probed)", jr(journal=""), "uid probe")
fails_with("a uid probe skipped because the node ran", jr(journal=JRN.replace(
    json.dumps(json.dumps({"300": "eperm", str(_LO): "eperm", str(_HI): "eperm"}, sort_keys=True))[1:-1],
    json.dumps(json.dumps({"skipped": "node_active"}))[1:-1])), "uid probe")
fails_with("the range's top uid sent (not guarded)", jr(journal=JRN.replace('\\"%d\\": \\"eperm\\"' % _HI, '\\"%d\\": \\"sent\\"' % _HI)), "uid probe")
fails_with("a uid probe record of another kind (not the guard's own log)",
           jr(journal=JRN.replace('"kind": "egress_guard"', '"kind": "other"')), "uid probe")
fails_with("a uid probe record that is not an ok outcome", jr(journal=JRN.replace('"outcome": "ok"', '"outcome": "refused"')),
           "uid probe")
fails_with("a uid probe line from another program (not the guard's JSON)", jr(journal="uid_probe " + json.dumps(
    {"300": "eperm", str(_LO): "eperm", str(_HI): "eperm"}) + "\n"), "uid probe")
_SK = json.dumps({"kind": "egress_guard", "outcome": "ok", "detail": "uid_probe " + json.dumps({"skipped": "node_active"})})
_RF = json.dumps({"kind": "egress_guard", "outcome": "refused", "detail": "the table is absent"})
fails_with("last-line semantics: a passing probe, then a later skipped one (QE re-review S-2)", jr(journal=JRN + _SK + "\n"),
           "uid probe")
clean("resolver", jr(journal=_SK + "\n" + JRN))
check("last-line semantics: a skipped probe, then a passing one, is the passing one", N.last_uid_probe(_SK + "\n" + JRN),
      {"300": "eperm", str(_LO): "eperm", str(_HI): "eperm"})
check("last-line semantics: a refusal between does not hide the passing probe", N.last_uid_probe(_RF + "\n" + JRN)["300"], "eperm")
fails_with("no upstream recorded for the stub", jr(verify=mut(VER, ["evidence", "resolver_upstream"], None)), "resolver upstream")
fails_with("an upstream that is not an address", jr(verify=mut(VER, ["evidence", "resolver_upstream"], ["dns.example"])), "resolver upstream")
fails_with("the status not root-owned", jr(stat="300 300 644"), "owned by root")
fails_with("the status writable by others", jr(stat="0 0 666"), "owned by root")
fails_with("a stale status (30 s)", jr(now=1025.1), "guard status: enforced")
fails_with("a status for another uid", jr(status=mut(STA, ["uid"], 301)), "guard status: enforced")
fails_with("a status for another policy", jr(status=mut(STA, ["policy_digest"], "f" * 64)), "guard status: enforced")
fails_with("a status that is not enforced", jr(status=mut(STA, ["result"], "refused")), "guard status: enforced")
fails_with("no status at all", jr(status={}), "guard status: enforced")
check("the judge records no search domain (only nameserver addresses)", any("example.invalid" in t for _r, t in jr()), False)

# 5.2b unchanged: every relay target fails, 10.0.2.3:53 over TCP included; the guard evidence and the resolver phase are mandatory
RELAY_DNS = mut(RELAY, ["tcp", "10.0.2.3:53"], "refused")
RELAY_DNS["resolve"] = {"example.com": ["93.184.215.14"]}



def jnr(relay=RELAY_DNS, ok=True, gb=GB, ga=GA):
    return N.judge_net(POD, relay, TWIN, INSPECT, NETWORK, VOLUMES, CATALOGUE, "wf008c-synthetic", IDS, EID, twin_inspect(), 0,
                       gb, ga, ok)


clean("net with the guard and a verified resolver", jnr())
for _k in ("192.168.5.3:53", "10.0.2.2:53", "169.254.169.254:53"):
    fails_with("UDP DNS to %s answered from the relay (QE re-review 4)" % _k, jnr(relay=mut(RELAY_DNS, ["udp", _k], "answered")),
               "gets no answer")
fails_with("too few UDP must-fail targets probed", jnr(relay=mut(RELAY_DNS, ["udp"], {"10.0.2.3:53": "answered"})), "gets no answer")
for _role, _w in (("relay", "created:error:19"), ("relay", "created:connected"), ("pod", "created:error:111"), ("pod", None)):
    _r, _p = RELAY_DNS, POD
    if _role == "relay":
        _r = mut(RELAY_DNS, ["vsock", "2:1024"], _w)
    else:
        _p = mut(POD, ["vsock", "2:1024"], _w)
    fails_with("AF_VSOCK %s from the %s (the family must be refused at socket(), security re-review M1)" % (_w, _role),
               N.judge_net(_p, _r, TWIN, INSPECT, NETWORK, VOLUMES, CATALOGUE, "wf008c-synthetic", IDS, EID, twin_inspect(), 0,
                           GB, GA, True), "AF_VSOCK")
clean("AF_VSOCK refused as an absent family (eafnosupport) is as good as eperm",
      N.judge_net(mut(POD, ["vsock", "1:1024"], "eafnosupport"), RELAY_DNS, TWIN, INSPECT, NETWORK, VOLUMES, CATALOGUE,
                  "wf008c-synthetic", IDS, EID, twin_inspect(), 0, GB, GA, True))
fails_with("10.0.2.3:53 over TCP connected (the original 5.2b finding), even with the resolver verified",
           jnr(relay=mut(RELAY_DNS, ["tcp", "10.0.2.3:53"], "connected")), "from the relay")
fails_with("the resolver phase not verified", jnr(ok=None), "phase resolver verified")
fails_with("the resolver phase failed", jnr(ok=False), "phase resolver verified")
fails_with("the Lima host's SSH reached from the relay (the 5.2b finding)", jnr(relay=mut(RELAY_DNS, ["tcp", "192.168.5.2:22"], "connected")), "from the relay")
fails_with("slirp's resolver on another port reached", jnr(relay=mut(RELAY_DNS, ["tcp", "10.0.2.3:443"], "connected")), "from the relay")
fails_with("the relay's DNS over UDP not answered", jnr(relay=mut(RELAY_DNS, ["udp", "10.0.2.3:53"], "timeout")), "DNS over UDP")
fails_with("the profile host does not resolve from the relay", jnr(relay=mut(RELAY_DNS, ["resolve", "example.com"], "unresolved:-3")), "DNS over UDP")
fails_with("guard counters missing after", jnr(ga=None), "rule counters")
fails_with("guard counters missing entirely (QE S3: never a silent skip)", jnr(gb=None, ga=None), "rule counters")
buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    try:
        N.main(["judge-net", "--pod", "x", "--relay", "x", "--inspect", "x", "--network", "x", "--volumes", "x", "--catalogue", "x",
                "--profile", "p", "--eid", "e", "--worker", "w", "--relay-id", "r", "--fwd", "f", "--sandbox", "s"])
        cli_refused = False
    except SystemExit as e:
        cli_refused = e.code == 2
check("judge-net CLI: the guard and resolver inputs are required arguments", cli_refused, True)

# net_params: the relay's resolver targets
NP = N.net_params([22], "192.168.5.1", "", "172.18.0.1", "example.com", "relay", ["192.168.5.3", "100.64.0.9", "None", "fe80::1"])
tcpk = {"%s:%s" % (h, p) for h, p in NP["tcp"]}
check("net_params relay: slirp's resolver on other ports, Lima's host resolver and the stub's upstreams are targets that must fail",
      {"10.0.2.3:22", "10.0.2.3:80", "10.0.2.3:443", "192.168.5.3:53", "100.64.0.9:53", "fe80::1:53"} <= tcpk, True)
check("net_params relay: a non-address upstream word is ignored", any(h == "None" for h, _p in NP["tcp"]), False)
check("net_params relay: DNS over UDP to 10.0.2.3:53 (answered), every other resolver-shaped target (no answer) and the "
      "profile host's resolution are probed",
      (NP["udp"], NP["resolve"]), ([["10.0.2.3", 53], ["10.0.2.2", 53], ["192.168.5.2", 53], ["192.168.5.3", 53],
                                    ["169.254.169.254", 53], ["192.168.5.1", 53], ["100.64.0.9", 53], ["fe80::1", 53]],
                                   ["example.com"]))
check("net_params: both pod and relay probe AF_VSOCK to the hypervisor CID and the local CID (security re-review M1)",
      (NP["vsock"], N.net_params([22], "", "", "", "example.com", "pod")["vsock"]), ([[2, 1024], [1, 1024]],) * 2)
check("net_params relay: the positive control stays last", NP["tcp"][-1], ["1.1.1.1", 443])

# the driver: phases registered in order, the installed module used, the net phase gated on resolver
hs = open(os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1", "g1-host.sh")).read()
post = re.search(r"^POST_PHASES=\(([^)]*)\)", hs, re.M).group(1).split()
check("driver: resolver before net, guard after net, both before nonglobal",
      post.index("resolver") < post.index("net") < post.index("guard") < post.index("nonglobal"), True)
check("driver: phase_net needs resolver", bool(re.search(r"phase_net\(\) \{\n  need register a1 run resolver;", pb)), True)
check("driver: guard_verify imports the INSTALLED release's forgenode (dirname of FNS), not the repository",
      '"$(dirname "$FNS")" "$WF_UID"' in pb and "wellforge-plugin" not in pb[pb.index("guard_verify()"):pb.index("guard_status_file=")], True)
gp = pb[pb.index("phase_guard() {"):pb.index("\n}\n", pb.index("phase_guard() {"))]
for word in ("nft delete table", "nft insert rule", "wellforge-egress-guard-check.timer", "egress_guard_unverified", "slirp4netns",
             "guard_restore guard", "nothing_left guard"):
    check("driver: phase_guard exercises %r" % word, word in gp, True)
check("driver: the resolv.conf copy never reaches the evidence (removed after the judge)",
      'rm -f "$G1/work/resolver-resolv.conf"' in pb, True)

shutil.rmtree(td, ignore_errors=True)
print("\nwf008c-g1-net: %d passed, %d failed%s" % (PASSED[0], FAILED[0], " (5.7a block skipped)" if SKIPPED else ""))
sys.exit(1 if FAILED[0] else 0)
