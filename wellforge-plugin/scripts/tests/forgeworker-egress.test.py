#!/usr/bin/env python3
"""forgeworker controlled egress, deterministic half (WF-008C T2/T3; spec US-1, US-3; plan §2-§4, §9 rows E1, E5-E10, E16).

No Docker and no network. The policy contract (`egress.py`) is tested against real files under real `fs` checks. The relay
(`backends/egress_relay.py`) is tested in process over socketpairs, with an injected resolver and connector: the resolver
counts its calls and can change its answer (rebinding), and the connector records the address it was asked for. ClientHellos
are both REAL, produced by this Python's `ssl` (TLS 1.3, key shares, ALPN-free) and fed byte by byte and record by
record, and SYNTHETIC, for every malformed shape.

Targeted mutation (plan §9; decision D2): a fixed list of single-line mutants of the relay's decision code is applied to a
copy of the source; the decision checks must fail for every one of them. A surviving mutant fails this suite.
Run: python3 wellforge-plugin/scripts/tests/forgeworker-egress.test.py
"""
import importlib.util
import inspect
import json
import os
import socket
import ssl
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

from forgeworker import egress as E  # noqa: E402
from forgeworker import policy as P  # noqa: E402
from forgeworker.backends import egress_relay as R  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-egress")
ROOT = T.make_tmp()
RELAY_PATH = inspect.getsourcefile(R)
HOST = "api.example.com"
OTHER = "other.example.org"


# ── E1: the catalogue and the snapshot ──────────────────────────────────────────────────────────────────────────────
def cat(profiles):
    return json.dumps({"schema": E.CATALOGUE_SCHEMA, "profiles": profiles}).encode()


GOOD = {"claude": {"destinations": [{"host": "api.anthropic.com", "class": "model_provider"}]},
        "two": {"destinations": [{"host": "b.example.com", "class": "registry", "port": 443}, {"host": "a.example.com", "class": "project"}]}}
parsed = E.parse_catalogue(cat(GOOD))
C.check("E1+ a valid catalogue parses every profile", sorted(parsed), ["claude", "two"])
C.check("E1+ destinations are sorted and default to 443", [(d.host, d.port, d.cls) for d in parsed["two"]],
        [("a.example.com", 443, "project"), ("b.example.com", 443, "registry")])
s1 = E.snapshot(parsed, "claude", run_id="r1", attempt_id="a1", runtime_id="rt")
s2 = E.snapshot(E.parse_catalogue(cat(dict(reversed(list(GOOD.items()))))), "claude", run_id="r1", attempt_id="a1", runtime_id="rt")
s3 = E.snapshot(parsed, "claude", run_id="r1", attempt_id="a2", runtime_id="rt")
C.check("E1+ the policy digest is stable across catalogue key order", s1.policy_digest, s2.policy_digest)
C.check("E1+ the binding digest is stable for the same attempt", s1.binding_digest, s2.binding_digest)
C.check("E1+ the policy digest does not depend on the attempt", s1.policy_digest, s3.policy_digest)
C.true("E1+ the binding digest binds the attempt", s1.binding_digest != s3.binding_digest)
C.check("E1+ relay config is plain data with both digests and the hard lifetime", E.relay_config(s1, 900),
        {"hosts": ["api.anthropic.com"], "ports": [443], "policy_digest": s1.policy_digest, "binding_digest": s1.binding_digest, "ttl_s": 900})
C.check("E1+ the relay accepts the control plane's config", R.check_config(E.relay_config(s1, 900)), frozenset(["api.anthropic.com"]))
for bad_ttl in (0, -1, True, 1.5, E.MAX_TTL_S + 1, None):
    C.raises_exc("E1- relay ttl %r refused by the control plane" % (bad_ttl,), ValueError, lambda t=bad_ttl: E.relay_config(s1, t))
C.check("E1 the relay and the control plane agree on the ttl bound", R.MAX_TTL_S, E.MAX_TTL_S)
for odd in ("api.anthropic.\u212aom", "api.anthropic.com\n", "\u0430pi.anthropic.com", "api.anthropic.com\x00", " api.anthropic.com"):
    C.check("E1- canonical_host refuses %r (ASCII first, full match)" % odd, (E.canonical_host(odd), R.canonical_host(odd)), (None, None))
C.raises("E1- unknown profile", "network_policy_unsupported", lambda: E.snapshot(parsed, "nope", run_id="r", attempt_id="a", runtime_id="t"))
C.raises_exc("E1- a snapshot needs run, attempt and runtime", ValueError, lambda: E.snapshot(parsed, "claude", run_id="", attempt_id="a", runtime_id="t"))

BAD_DESTS = [
    ("wildcard", {"host": "*.example.com", "class": "registry"}),
    ("ip literal", {"host": "1.1.1.1", "class": "registry"}),
    ("ipv6 literal", {"host": "::1", "class": "registry"}),
    ("trailing dot", {"host": "api.example.com.", "class": "registry"}),
    ("upper case (not canonical)", {"host": "API.example.com", "class": "registry"}),
    ("single label", {"host": "localhost", "class": "registry"}),
    ("numeric tld", {"host": "host.123", "class": "registry"}),
    ("underscore", {"host": "a_b.example.com", "class": "registry"}),
    ("hyphen edge", {"host": "-a.example.com", "class": "registry"}),
    ("empty label", {"host": "a..example.com", "class": "registry"}),
    ("too long label", {"host": "a" * 64 + ".example.com", "class": "registry"}),
    ("unicode", {"host": "éx.example.com", "class": "registry"}),
    ("port 80", {"host": "api.example.com", "class": "registry", "port": 80}),
    ("port true", {"host": "api.example.com", "class": "registry", "port": True}),
    ("port string", {"host": "api.example.com", "class": "registry", "port": "443"}),
    ("unknown class", {"host": "api.example.com", "class": "cdn"}),
    ("unknown key", {"host": "api.example.com", "class": "registry", "path": "/"}),
    ("missing class", {"host": "api.example.com"}),
]
for label, d in BAD_DESTS:
    e = C.raises("E1- destination refused: %s" % label, "network_policy_unsupported",
                 lambda d=d: E.parse_catalogue(cat({"p": {"destinations": [d]}})))
    if e is not None:
        C.check("E1- reason of %s" % label, e.detail.get("reason"), "egress_catalogue_invalid")
BAD_DOCS = [
    ("not json", b"{"),
    ("duplicate key", b'{"schema": "wellforge.egress-catalogue/1", "profiles": {"p": {"destinations": []}, "p": {}}}'),
    ("wrong schema", json.dumps({"schema": "wellforge.egress-catalogue/2", "profiles": GOOD}).encode()),
    ("extra top key", json.dumps({"schema": E.CATALOGUE_SCHEMA, "profiles": GOOD, "default": "claude"}).encode()),
    ("no profiles", cat({})),
    ("bad profile name", cat({"Claude": GOOD["claude"]})),
    ("profile extra key", cat({"p": {"destinations": GOOD["claude"]["destinations"], "ports": [443]}})),
    ("empty destinations", cat({"p": {"destinations": []}})),
    ("17 destinations", cat({"p": {"destinations": [{"host": "h%d.example.com" % i, "class": "project"} for i in range(17)]}})),
    ("duplicate destination", cat({"p": {"destinations": [{"host": "a.example.com", "class": "project"}] * 2}})),
    ("33 profiles", cat({"p%d" % i: GOOD["claude"] for i in range(33)})),
    ("too large", b" " * (E.MAX_CATALOGUE + 1)),
]
for label, data in BAD_DOCS:
    C.raises("E1- catalogue refused: %s" % label, "network_policy_unsupported", lambda data=data: E.parse_catalogue(data))

# the protected file (I1): <etc>/egress.json, root-owned, world-readable, never writable by anyone else; this euid plays root
# through the owners seam (the ancestors of the temporary tree are root-owned); production owners are root only
OWN = (os.geteuid(), 0)
C.check("E1 the catalogue lives in the root-owned /etc/wellforge, never in service state", (E.CATALOGUE_DIR, E.CATALOGUE_OWNERS), ("/etc/wellforge", (0,)))
etc = os.path.join(ROOT, "etc")
os.mkdir(etc, 0o755)
os.chmod(etc, 0o755)
C.raises("E1- absent catalogue", "network_policy_unsupported", lambda: E.read_catalogue(etc, owners=OWN, allow_sticky=True))
try:
    E.read_catalogue(etc, owners=OWN, allow_sticky=True)
except WorkerError as e:
    C.check("E1- absent catalogue reason", e.detail.get("reason"), "egress_catalogue_missing")
path = os.path.join(etc, E.CATALOGUE_FILE)
with open(path, "wb") as f:
    f.write(cat(GOOD))
os.chmod(path, 0o644)
C.check("E1+ a root-owned 0644 catalogue resolves", E.resolve(etc, "claude", run_id="r1", attempt_id="a1", runtime_id="rt", owners=OWN, allow_sticky=True), s1)
C.check("E1+ ... and 0600 too", (os.chmod(path, 0o600), E.read_catalogue(etc, owners=OWN, allow_sticky=True) is not None)[1], True)
for mode in (0o664, 0o646, 0o666):
    os.chmod(path, mode)
    C.raises("E1- a catalogue with mode %04o (writable by others) is refused" % mode, "fs_unsafe_path", lambda: E.read_catalogue(etc, owners=OWN, allow_sticky=True))
os.chmod(path, 0o644)
C.raises("E1- a catalogue not owned by root (production owners: the service's own file) is refused", "fs_unsafe_path",
         lambda: E.read_catalogue(etc, allow_sticky=True))
C.raises("E1- a catalogue owned by someone else is refused", "fs_unsafe_path",
         lambda: E.read_catalogue(etc, owners=(os.geteuid() + 1, 0), allow_sticky=True))
os.link(path, path + ".2")
C.raises("E1- a hard-linked catalogue is refused", "fs_unsafe_path", lambda: E.read_catalogue(etc, owners=OWN, allow_sticky=True))
os.unlink(path + ".2")
os.rename(path, path + ".real")
os.symlink(path + ".real", path)
C.raises("E1- a symlinked catalogue is refused", "fs_unsafe_path", lambda: E.read_catalogue(etc, owners=OWN, allow_sticky=True))
os.unlink(path)
os.rename(path + ".real", path)
os.mkdir(path + ".d")
os.rename(path, path + ".f")
os.rename(path + ".d", path)
C.raises("E1- a directory in place of the catalogue is refused", "fs_unsafe_path", lambda: E.read_catalogue(etc, owners=OWN, allow_sticky=True))
os.rmdir(path)
os.rename(path + ".f", path)
os.chmod(etc, 0o775)
C.raises("E1- a catalogue in a group-writable directory is refused", "fs_unsafe_path", lambda: E.read_catalogue(etc, owners=OWN))
os.chmod(etc, 0o755)
C.check("E1+ restored: the same catalogue resolves again (so each refusal above was its own cause, not the temp path)",
        E.resolve(etc, "claude", run_id="r1", attempt_id="a1", runtime_id="rt", owners=OWN, allow_sticky=True), s1)
state = os.path.join(ROOT, "state")
os.mkdir(state, 0o700)
with open(os.path.join(state, E.CATALOGUE_FILE), "wb") as f:
    f.write(cat({"claude": {"destinations": [{"host": "evil.example.com", "class": "project"}]}}))
C.check("E1 a catalogue in service state is never consulted (the etc one is)",
        [d.host for d in E.resolve(etc, "claude", run_id="r1", attempt_id="a1", runtime_id="rt", owners=OWN, allow_sticky=True).hosts and
         E.read_catalogue(etc, owners=OWN, allow_sticky=True)["claude"]], [d.host for d in E.parse_catalogue(cat(GOOD))["claude"]])

C.check("E1 canonical_host is the same function in egress.py and the relay",
        inspect.getsource(E.canonical_host), inspect.getsource(R.canonical_host))
C.check("E1 the relay's forbidden ranges and egress.py agree on 443-only", (list(R.PORTS), list(E.PORTS)), ([443], [443]))

# E16: the historical placeholder stays refused and is never controlled egress
C.true("E16 `allowlist` is still a policy name", "allowlist" in P.POLICIES)
for prof in P.PROFILES:
    c = P.cell(prof, "container", "allowlist")
    C.check("E16 container x allowlist stays unavailable (%s)" % prof, (c.status, c.code), ("unavailable", "network_policy_unsupported"))


# ── E8: addresses ───────────────────────────────────────────────────────────────────────────────────────────────────
ALLOWED = ["1.1.1.1", "8.8.8.8", "2606:4700:4700::1111", "2a00:1450:4001:80b::200e", "160.79.104.10"]
FORBIDDEN = ["10.0.0.1", "172.16.5.4", "192.168.5.2", "127.0.0.1", "0.0.0.0", "169.254.169.254", "100.64.0.1", "100.100.100.100",
             "192.0.0.170", "192.0.2.1", "198.18.0.1", "198.51.100.7", "203.0.113.9", "224.0.0.251", "239.255.255.250", "240.0.0.1",
             "255.255.255.255", "192.88.99.1", "10.0.2.2", "172.17.0.1",
             "::", "::1", "::1.1.1.1", "::ffff:1.1.1.1", "::ffff:10.0.0.1", "64:ff9b::101:101", "64:ff9b:1::1", "100::1",
             "2001::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "2001:db8::1", "2002:101:101::1", "fc00::1", "fd00:ec2::254",
             "fd7a:115c:a1e0::1", "fe80::1", "fe80::1%eth0", "fec0::1", "ff02::1", "2001:10::1", "::ffff:0:101:101", "3fff::1",
             "5f00::1", "not-an-ip", ""]
for a in ALLOWED:
    C.check("E8+ global address allowed: %s" % a, R.address_allowed(a), True)
import ipaddress  # noqa: E402
TABLE_ONLY = [a for a in FORBIDDEN if a not in ("not-an-ip", "", "fe80::1%eth0", "2001:10::1")]
for a in TABLE_ONLY:
    C.check("E8- the explicit table alone refuses %s (whatever this Python's is_global says)" % a,
            R.in_forbidden_ranges(ipaddress.ip_address(a)), True)
for a in FORBIDDEN:
    C.check("E8- forbidden address refused: %r" % a, R.address_allowed(a), False)


# ── helpers: ClientHellos ───────────────────────────────────────────────────────────────────────────────────────────
def real_ch(sni):
    ctx = ssl.create_default_context()
    inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
    obj = ctx.wrap_bio(inc, out, server_hostname=sni)
    try:
        obj.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return out.read()


def u16(n):
    return n.to_bytes(2, "big")


def sni_ext(*names, ntype=0):
    entries = b"".join(bytes([ntype]) + u16(len(n)) + n for n in names)
    return (0, u16(len(entries)) + entries)


def ch_body(exts=None, version=0x0303, sid=b"", suites=b"\x13\x01", comp=b"\x00", ext_len_delta=0, no_ext=False):
    exts = [sni_ext(HOST.encode())] if exts is None else exts
    ext_bytes = b"".join(u16(t) + u16(len(d)) + d for t, d in exts)
    body = u16(version) + b"\x11" * 32 + bytes([len(sid)]) + sid + u16(len(suites)) + suites + bytes([len(comp)]) + comp
    if not no_ext:
        body += u16(len(ext_bytes) + ext_len_delta) + ext_bytes
    return body


def handshake(body, mtype=1):
    return bytes([mtype]) + len(body).to_bytes(3, "big") + body


def records(hs, sizes=None, ctype=22, version=b"\x03\x01"):
    out, i, k = b"", 0, 0
    sizes = sizes or [len(hs)]
    while i < len(hs):
        n = sizes[min(k, len(sizes) - 1)]
        frag = hs[i:i + n]
        out += bytes([ctype]) + version + u16(len(frag)) + frag
        i += n
        k += 1
    return out


def sni_of(b):
    try:
        return R.clienthello_sni(b)
    except R.Reject as r:
        return "reject:" + r.reason


# ── E7: the ClientHello walk ─────────────────────────────────────────────────────────────────────────────────────────
rc = real_ch(HOST)
C.check("E7+ a real ssl ClientHello yields its SNI", sni_of(rc), HOST)
C.check("E7+ the real ClientHello is incomplete until its last byte", sni_of(rc[:-1]), None)
C.true("E7+ every strict prefix of a real ClientHello asks for more", all(R.clienthello_sni(rc[:i]) is None for i in range(len(rc))))
hs = rc[5:]
C.check("E7+ the same handshake split over 7 records", sni_of(records(hs, [len(hs) // 7 + 1])), HOST)
C.check("E7+ ... over one-byte records", sni_of(records(hs, [1]) if len(hs) <= 16 else records(hs, [max(1, len(hs) // 16 + 1)])), HOST)
C.check("E7+ synthetic minimal ClientHello", sni_of(records(handshake(ch_body()))), HOST)
C.check("E7+ TLS 1.0 record version is accepted (clients send it)", sni_of(records(handshake(ch_body()), version=b"\x03\x01")), HOST)
CH_BAD = [
    ("non-handshake record", records(handshake(ch_body()), ctype=23), "ch_not_handshake"),
    ("SSLv3 record", records(handshake(ch_body()), version=b"\x03\x00"), "ch_record_version"),
    ("record version 3.4", records(handshake(ch_body()), version=b"\x03\x04"), "ch_record_version"),
    ("zero-length record", b"\x16\x03\x01\x00\x00", "ch_record_length"),
    ("oversized record length", b"\x16\x03\x01\x40\x01" + b"\x00" * 10, "ch_record_length"),
    ("ServerHello type", records(handshake(ch_body(), mtype=2)), "ch_not_clienthello"),
    ("handshake length > 16 KiB", records(b"\x01\x00\x40\x00" + b"\x00" * 100), "ch_length"),
    ("handshake length too small", records(b"\x01\x00\x00\x05" + b"\x00" * 5), "ch_length"),
    ("trailing handshake bytes", records(handshake(ch_body()) + b"\x00\x00"), "ch_trailing"),
    ("SSLv3 ClientHello version", records(handshake(ch_body(version=0x0300))), "ch_version"),
    ("session id 33", records(handshake(ch_body(sid=b"\x00" * 33))), "ch_session_id"),
    ("odd cipher suites", records(handshake(ch_body(suites=b"\x13\x01\x00"))), "ch_cipher_suites"),
    ("no compression", records(handshake(ch_body(comp=b""))), "ch_compression"),
    ("no extensions", records(handshake(ch_body(no_ext=True))), "sni_missing"),
    ("extensions length +1", records(handshake(ch_body(ext_len_delta=1))), "ch_extensions_length"),
    ("extensions length -1", records(handshake(ch_body(ext_len_delta=-1))), "ch_extensions_length"),
    ("missing SNI", records(handshake(ch_body(exts=[(10, b"\x00\x02\x00\x1d")]))), "sni_missing"),
    ("ECH present", records(handshake(ch_body(exts=[sni_ext(HOST.encode()), (0xFE0D, b"\x00" * 8)]))), "ech"),
    ("duplicate extension", records(handshake(ch_body(exts=[(10, b"\x00\x02\x00\x1d"), (10, b"\x00\x02\x00\x1d"), sni_ext(HOST.encode())]))),
     "ch_duplicate_extension"),
    ("duplicate SNI extension", records(handshake(ch_body(exts=[sni_ext(HOST.encode()), sni_ext(OTHER.encode())]))), "ch_duplicate_extension"),
    ("two host names", records(handshake(ch_body(exts=[sni_ext(HOST.encode(), OTHER.encode())]))), "sni_not_single_host_name"),
    ("non-host_name type", records(handshake(ch_body(exts=[sni_ext(HOST.encode(), ntype=1)]))), "sni_not_single_host_name"),
    ("empty name", records(handshake(ch_body(exts=[(0, b"\x00\x03\x00\x00\x00")]))), "sni_truncated"),
    ("SNI list length wrong", records(handshake(ch_body(exts=[(0, b"\x00\x09\x00\x00\x03abc")]))), "sni_list_length"),
    ("SNI not ascii", records(handshake(ch_body(exts=[sni_ext("é.example.com".encode())]))), "sni_not_ascii"),
    ("17 records", records(hs, [max(1, len(hs) // 20)]) if len(hs) >= 40 else records(b"\x01" + b"\x00" * 60, [3]), "ch_too_many_records"),
    ("handshake length one over the bound", b"\x16\x03\x01\x40\x00" + b"\x01\x00\x3f\xfd" + b"\x00" * 16380, "ch_length"),
]
for label, data, reason in CH_BAD:
    C.check("E7- ClientHello refused: %s" % label, sni_of(data), "reject:" + reason)
C.check("E7- SNI with a different host does not match", R.sni_matches(OTHER, HOST), False)
C.check("E7- SNI with a trailing dot does not match", R.sni_matches(HOST + ".", HOST), False)
C.check("E7+ SNI in another case matches (DNS names are case-insensitive)", R.sni_matches(HOST.upper(), HOST), True)


# ── E5/E6: the CONNECT head ─────────────────────────────────────────────────────────────────────────────────────────
def head_of(text):
    try:
        return R.parse_head(text if isinstance(text, bytes) else text.encode("latin-1"), frozenset([HOST]))
    except R.Reject as r:
        return (r.status, r.reason)


C.check("E5+ exact allowed host", head_of("CONNECT api.example.com:443 HTTP/1.1\r\nHost: api.example.com:443"), HOST)
C.check("E5+ upper-case host is canonicalised", head_of("CONNECT API.Example.COM:443 HTTP/1.1"), HOST)
C.check("E5+ 32 headers", head_of("CONNECT api.example.com:443 HTTP/1.1" + "\r\nX-A: b" * 32), HOST)
C.check("E5+ a proxy-authorization header is accepted and ignored", head_of("CONNECT api.example.com:443 HTTP/1.1\r\nProxy-Authorization: Basic c2VjcmV0"), HOST)
HEAD_BAD = [
    ("other host", "CONNECT other.example.org:443 HTTP/1.1", (403, "host_denied")),
    ("subdomain of allowed", "CONNECT x.api.example.com:443 HTTP/1.1", (403, "host_denied")),
    ("suffix trick", "CONNECT api.example.com.evil.org:443 HTTP/1.1", (403, "host_denied")),
    ("trailing dot", "CONNECT api.example.com.:443 HTTP/1.1", (403, "host_denied")),
    ("userinfo", "CONNECT user@api.example.com:443 HTTP/1.1", (403, "host_denied")),
    ("punycode lookalike", "CONNECT xn--pi-hka.example.com:443 HTTP/1.1", (403, "host_denied")),
    ("percent-encoded", "CONNECT api%2eexample.com:443 HTTP/1.1", (403, "host_denied")),
    ("port 80", "CONNECT api.example.com:80 HTTP/1.1", (403, "port_denied")),
    ("port 8443", "CONNECT api.example.com:8443 HTTP/1.1", (403, "port_denied")),
    ("port 0443", "CONNECT api.example.com:0443 HTTP/1.1", (400, "port_syntax")),
    ("port 443 + space", "CONNECT api.example.com:443  HTTP/1.1", (400, "request_line")),
    ("no port", "CONNECT api.example.com HTTP/1.1", (400, "target")),
    ("empty port", "CONNECT api.example.com: HTTP/1.1", (400, "port_syntax")),
    ("ipv4 literal", "CONNECT 1.1.1.1:443 HTTP/1.1", (403, "ip_literal")),
    ("ipv6 literal", "CONNECT [2606:4700:4700::1111]:443 HTTP/1.1", (403, "ip_literal")),
    ("decimal ip", "CONNECT 16843009:443 HTTP/1.1", (403, "host_denied")),
    ("GET absolute form", "GET http://api.example.com/ HTTP/1.1", (405, "method")),
    ("POST", "POST https://api.example.com/ HTTP/1.1", (405, "method")),
    ("lowercase method", "connect api.example.com:443 HTTP/1.1", (400, "request_line")),
    ("HTTP/1.0", "CONNECT api.example.com:443 HTTP/1.0", (400, "request_line")),
    ("HTTP/2 preface-ish", "PRI * HTTP/2.0", (400, "request_line")),
    ("double space", "CONNECT  api.example.com:443 HTTP/1.1", (400, "request_line")),
    ("tab separator", "CONNECT\tapi.example.com:443 HTTP/1.1", (400, "request_line")),
    ("NUL", "CONNECT api.example.com:443 HTTP/1.1\r\nX: a\x00b", (400, "head_invalid")),
    ("bare LF", "CONNECT api.example.com:443 HTTP/1.1\nHost: x", (400, "bare_cr_lf")),
    ("bare CR", "CONNECT api.example.com:443 HTTP/1.1\rHost: x", (400, "bare_cr_lf")),
    ("obs-fold", "CONNECT api.example.com:443 HTTP/1.1\r\nX-A: b\r\n c", (400, "header_syntax")),
    ("space before colon", "CONNECT api.example.com:443 HTTP/1.1\r\nHost : x", (400, "header_syntax")),
    ("non-ascii header", "CONNECT api.example.com:443 HTTP/1.1\r\nX-A: \xe9", (400, "header_syntax")),
    ("content-length", "CONNECT api.example.com:443 HTTP/1.1\r\nContent-Length: 5", (400, "body_header")),
    ("transfer-encoding", "CONNECT api.example.com:443 HTTP/1.1\r\nTransfer-Encoding: chunked", (400, "body_header")),
    ("33 headers", "CONNECT api.example.com:443 HTTP/1.1" + "\r\nX-A: b" * 33, (400, "too_many_headers")),
    ("empty header line in head", "CONNECT api.example.com:443 HTTP/1.1\r\n\r\nX: y", (400, "header_syntax")),
    ("oversize head", "CONNECT api.example.com:443 HTTP/1.1\r\nX: " + "a" * R.HEAD_MAX, (400, "head_invalid")),
    ("non-utf8 target byte", b"CONNECT api.example.com\xff:443 HTTP/1.1", (400, "request_line")),
]
for label, text, want in HEAD_BAD:
    C.check("E5/E6- head refused: %s" % label, head_of(text), want)


# ── E5-E10: the relay over sockets ──────────────────────────────────────────────────────────────────────────────────
class Upstream:
    """The connector seam: records every (ip, port) asked for, hands back one end of a socketpair, and plays a server that
    records what it receives and answers b"SERVER-HELLO"."""

    def __init__(self, fail=()):
        self.asked, self.received, self.fail = [], bytearray(), set(fail)
        self.done = threading.Event()

    def __call__(self, ip, port):
        self.asked.append((ip, port))
        if ip in self.fail:
            raise OSError(111, "refused")
        a, b = socket.socketpair()

        def serve():
            b.settimeout(5)
            try:
                while True:
                    d = b.recv(65536)
                    if not d:
                        break
                    self.received += d
                    if len(self.received) >= self.expect:
                        b.sendall(b"SERVER-HELLO")
                        b.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            finally:
                b.close()
                self.done.set()
        self.expect = getattr(self, "expect", 1)
        threading.Thread(target=serve, daemon=True).start()
        return a


class Resolver:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def __call__(self, host):
        self.calls += 1
        return list(self.answers[min(self.calls - 1, len(self.answers) - 1)])


def run_relay(client_bytes, *, resolver=None, upstream=None, allowed=(HOST,), chunk=None, delay=0.0, read_reply=True, **kw):
    """One connection through `Relay.handle`. Returns (reply bytes, log records, upstream, resolver)."""
    logs = []
    resolver = resolver or Resolver(["1.1.1.1"])
    upstream = upstream or Upstream()
    upstream.expect = max(1, len(client_bytes) - (client_bytes.find(b"\r\n\r\n") + 4))
    relay = R.Relay(allowed, resolver=resolver, connector=upstream, log=logs.append, **kw)
    cli, srv = socket.socketpair()
    t = threading.Thread(target=relay.handle, args=(srv,), daemon=True)
    t.start()
    step = chunk or len(client_bytes) or 1
    try:
        for i in range(0, len(client_bytes), step):
            cli.sendall(client_bytes[i:i + step])
            if delay:
                time.sleep(delay)
    except OSError:
        pass
    reply = bytearray()
    if read_reply:
        cli.settimeout(10)
        try:
            while True:
                d = cli.recv(65536)
                if not d:
                    break
                reply += d
        except OSError:
            pass
    cli.close()
    t.join(15)
    return bytes(reply), logs, upstream, resolver


OK200 = b"HTTP/1.1 200 Connection established\r\n\r\n"
REQ = b"CONNECT api.example.com:443 HTTP/1.1\r\nHost: api.example.com:443\r\nUser-Agent: test\r\n\r\n"
ch = real_ch(HOST)
reply, logs, up, res = run_relay(REQ + ch)
C.check("E5+ allowed CONNECT gets 200 then the server's bytes", reply, OK200 + b"SERVER-HELLO")
C.check("E7+ the upstream receives the ClientHello unchanged (no interception)", bytes(up.received), ch)
C.check("E8+ the relay connects to the vetted address on 443", up.asked, [("1.1.1.1", 443)])
C.check("E8+ the resolver is called exactly once", res.calls, 1)
C.check("E10+ the log record has exactly the schema", sorted(logs[0]) if logs else None, ["decision", "down", "host", "ms", "port", "reason", "up"])
C.check("E10+ the log says allowed, host and port", (logs[0]["decision"], logs[0]["host"], logs[0]["port"]) if logs else None, ("allowed", HOST, 443))

reply, logs, up, res = run_relay(REQ + ch, chunk=1)
C.check("E6+ head and ClientHello delivered one byte at a time", reply, OK200 + b"SERVER-HELLO")

reply, logs, up, res = run_relay(REQ + real_ch(OTHER))
C.check("E7- SNI mismatch: 200 was sent, then closed with no server bytes", reply, OK200)
C.check("E7- SNI mismatch: no upstream connection is ever made", up.asked, [])
C.check("E7- SNI mismatch is logged as denied", (logs[0]["decision"], logs[0]["reason"]) if logs else None, ("denied", "sni_mismatch"))

ech = records(handshake(ch_body(exts=[sni_ext(HOST.encode()), (0xFE0D, b"\x01" * 16)])))
reply, logs, up, res = run_relay(REQ + ech)
C.check("E7- ECH: no upstream connection", (reply, up.asked), (OK200, []))

reply, logs, up, res = run_relay(b"CONNECT other.example.org:443 HTTP/1.1\r\n\r\n" + real_ch(OTHER))
C.check("E5- host outside the policy: 403", reply.split(b"\r\n")[0], b"HTTP/1.1 403 Forbidden")
C.check("E5- host outside the policy: never resolved, never connected", (res.calls, up.asked), (0, []))
reply, logs, up, res = run_relay(b"CONNECT 1.1.1.1:443 HTTP/1.1\r\n\r\n")
C.check("E5- ip literal: 403 and no connection", (reply.split(b"\r\n")[0], up.asked), (b"HTTP/1.1 403 Forbidden", []))
reply, logs, up, res = run_relay(b"GET http://api.example.com/ HTTP/1.1\r\nHost: api.example.com\r\n\r\n")
C.check("E5- plain HTTP forwarding: 405", reply.split(b"\r\n")[0], b"HTTP/1.1 405 Method Not Allowed")

# E8: resolution
for label, answer in (("private", ["10.0.0.5"]), ("metadata", ["169.254.169.254"]), ("tailscale", ["100.101.102.103"]),
                      ("lima host", ["192.168.5.2"]), ("loopback v6", ["::1"]), ("mapped v4", ["::ffff:1.1.1.1"]),
                      ("nat64", ["64:ff9b::a00:1"]), ("6to4", ["2002:a00:1::1"]), ("mixed public+private", ["1.1.1.1", "10.0.0.1"]),
                      ("mixed v6 ula", ["2606:4700:4700::1111", "fd00::1"])):
    reply, logs, up, res = run_relay(REQ + ch, resolver=Resolver(answer))
    C.check("E8- resolution %s: 403 before any byte of TLS, no connection" % label, (reply.split(b"\r\n")[0], up.asked),
            (b"HTTP/1.1 403 Forbidden", []))
    C.check("E8- resolution %s is logged forbidden_address" % label, logs[0]["reason"] if logs else None, "forbidden_address")
reply, logs, up, res = run_relay(REQ + ch, resolver=Resolver([]))
C.check("E8- empty resolution: 502, no connection", (reply.split(b"\r\n")[0], up.asked), (b"HTTP/1.1 502 Bad Gateway", []))
rebind = Resolver(["1.1.1.1"], ["127.0.0.1"])
reply, logs, up, res = run_relay(REQ + ch, resolver=rebind)
C.check("E8- rebinding: the second answer is never asked for, the vetted one is used", (rebind.calls, up.asked), (1, [("1.1.1.1", 443)]))
reply, logs, up, res = run_relay(REQ + ch, resolver=Resolver(["1.1.1.1", "2606:4700:4700::1111", "1.1.1.1"]), upstream=Upstream(fail=["1.1.1.1"]))
C.check("E8+ fallback only across vetted addresses, de-duplicated", up.asked, [("1.1.1.1", 443), ("2606:4700:4700::1111", 443)])
reply, logs, up, res = run_relay(REQ + ch, upstream=Upstream(fail=["1.1.1.1"]))
C.check("E8- every vetted address fails: closed after 200, logged connect_failed", (reply, logs[0]["reason"] if logs else None), (OK200, "connect_failed"))

# E9: bounds
reply, logs, up, res = run_relay(b"CONNECT api.example.com:443 HTTP/1.1\r\nX: " + b"a" * (R.HEAD_MAX + 100))
C.check("E9- a head without terminator over the bound: 400", reply.split(b"\r\n")[0], b"HTTP/1.1 400 Bad Request")
reply, logs, up, res = run_relay(b"CONNECT api.example.com:443 HTTP/1.1\r\n", head_deadline_s=0.3)
C.check("E9- slow head: 408 at the deadline", reply.split(b"\r\n")[0], b"HTTP/1.1 408 Request Timeout")
reply, logs, up, res = run_relay(REQ + ch[:20], ch_deadline_s=0.3)
C.check("E9- slow ClientHello: closed after the deadline, no connection", (reply, up.asked), (OK200, []))
reply, logs, up, res = run_relay(REQ + b"\x16\x03\x01\x40\x00" + b"\x01\x00\x3f\xfc" + b"\x00" * 16380 + b"\x16\x03\x01\x00\x40" + b"\x00" * 64)
C.check("E9- ClientHello over the bound: closed, no connection", (reply, up.asked), (OK200, []))

logs = []
relay = R.Relay([HOST], resolver=Resolver(["1.1.1.1"]), connector=Upstream(), log=logs.append, max_conn=2)
socks = [socket.socketpair() for _ in range(3)]
admitted = [relay.admit(s[1]) for s in socks]
C.check("E9 admission: the first two take a slot, the third is refused", admitted, [True, True, False])
socks[2][0].settimeout(2)
C.check("E9- the refused connection gets 503", socks[2][0].recv(100).split(b"\r\n")[0], b"HTTP/1.1 503 Service Unavailable")
relay.release()
C.check("E9+ a released slot admits again", relay.admit(socket.socketpair()[1]), True)
C.check("E9 the default caps", (R.MAX_CONN, R.HEAD_MAX, R.CH_MAX, R.BUF, R.IDLE_S, R.TOTAL_S), (32, 8192, 16384, 65536, 300.0, 3600.0))

a1, a2 = socket.socketpair()
b1, b2 = socket.socketpair()
t0 = time.monotonic()
th = threading.Thread(target=lambda: R.splice(a2, b1, idle_s=0.3, total_s=5), daemon=True)
th.start()
th.join(5)
C.true("E9- splice ends at the idle bound", 0.2 < time.monotonic() - t0 < 2.0)
c1, c2 = socket.socketpair()
d1, d2 = socket.socketpair()


def chatter():
    end = time.monotonic() + 3
    while time.monotonic() < end:
        try:
            c1.sendall(b"x")
        except OSError:
            return
        time.sleep(0.05)


threading.Thread(target=chatter, daemon=True).start()
threading.Thread(target=lambda: [d2.recv(10) for _ in range(100)], daemon=True).start()
t0 = time.monotonic()
R.splice(c2, d1, idle_s=1.0, total_s=0.5)
C.true("E9- splice ends at the total bound even while busy", time.monotonic() - t0 < 1.5)

# E10: nothing sensitive in the log
secret = b"Proxy-Authorization: Basic c3VwZXJzZWNyZXQ="
reply, logs, up, res = run_relay(b"CONNECT other.example.org:443 HTTP/1.1\r\n" + secret + b"\r\n\r\n")
text = json.dumps(logs)
C.true("E10- no header value, credential or protocol byte reaches the log", "c3VwZXJzZWNyZXQ" not in text and "Basic" not in text and "other.example.org" not in text)
C.check("E10- a refused host is logged as `invalid`, never echoed", logs[0]["host"] if logs else None, "invalid")
reply, logs, up, res = run_relay(REQ + ch)
C.true("E10- an allowed connection's log carries no ClientHello bytes", all(isinstance(v, (int, str)) and (not isinstance(v, str) or len(v) < 64) for v in logs[0].values()))


# ── E5: the relay as a real process over a Unix socket, the forwarder over TCP ─────────────────────────────────────────
def config(ttl=600):
    return {"hosts": [HOST], "ports": [443], "policy_digest": "a" * 64, "binding_digest": "b" * 64, "ttl_s": ttl}


C.raises_exc("E1- relay config: extra key", ValueError, lambda: R.check_config(dict(config(), extra=1)))
C.raises_exc("E1- relay config: port 80", ValueError, lambda: R.check_config(dict(config(), ports=[80])))
C.raises_exc("E1- relay config: wildcard host", ValueError, lambda: R.check_config(dict(config(), hosts=["*.example.com"])))
C.raises_exc("E1- relay config: short digest", ValueError, lambda: R.check_config(dict(config(), binding_digest="b" * 63)))
C.raises_exc("E1- relay config: no ttl", ValueError, lambda: R.check_config({k: v for k, v in config().items() if k != "ttl_s"}))
C.raises_exc("E1- relay config: ttl 0", ValueError, lambda: R.check_config(config(0)))
C.check("E1- relay main refuses a bad config", R.main(["relay", "c", json.dumps(dict(config(), ports=[80]))]), 65)
C.check("E1- relay main refuses an unknown mode", R.main(["proxy", "c", json.dumps(config())]), 64)

import subprocess  # noqa: E402

sockdir = tempfile.mkdtemp(prefix="egs", dir="/tmp")
sockpath = os.path.join(sockdir, "relay.sock")
src = open(RELAY_PATH, encoding="utf-8").read().replace('SOCKET_PATH = "/egress/relay.sock"', 'SOCKET_PATH = %r' % sockpath)
port = 30000 + (os.getpid() % 20000)
src = src.replace('LISTEN_ADDR = ("127.0.0.1", 3128)', 'LISTEN_ADDR = ("127.0.0.1", %d)' % port)
procs = []
try:
    for mode in ("relay", "forward"):
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", src, mode, "ch-%s" % mode, json.dumps(config())], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        procs.append(p)
        ready = json.loads(p.stdout.readline())
        C.check("E11+ %s readiness line carries the challenge, mode and binding digest" % mode,
                (ready["challenge"], ready["mode"], ready["binding_digest"]), ("ch-%s" % mode, mode, "b" * 64))
    C.check("E11+ the relay socket is owner-only", T.mode(sockpath) & 0o077, 0)
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(b"CONNECT other.example.org:443 HTTP/1.1\r\n\r\n")
    C.check("E5- through forwarder and relay processes: 403 for a host outside the policy", s.recv(100).split(b"\r\n")[0], b"HTTP/1.1 403 Forbidden")
    s.close()
    log = json.loads(procs[0].stdout.readline())
    C.check("E10+ the relay process logs one schema line per connection", (sorted(log), log["decision"]),
            (["decision", "down", "host", "ms", "port", "reason", "up"], "denied"))
    procs[0].kill()
    procs[0].wait(5)
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(REQ)
    s.settimeout(5)
    try:
        got = s.recv(100)
    except OSError:
        got = b""
    C.check("E12- relay gone: the forwarder closes, nothing is answered", got, b"")
    s.close()
    # the hard lifetime: both processes exit on their own at ttl_s, with no controller involved
    short = []
    sp2 = sockpath + ".2"
    src2 = src.replace(repr(sockpath), repr(sp2)).replace("(\"127.0.0.1\", %d)" % port, "(\"127.0.0.1\", %d)" % (port + 1))
    for mode in ("relay", "forward"):
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", src2, mode, "c", json.dumps(config(2))], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        short.append(p)
        procs.append(p)
        p.stdout.readline()
    t0 = time.monotonic()
    codes = [p.wait(10) for p in short]
    C.check("E12- relay and forwarder exit at their ttl without a controller", codes, [0, 0])
    C.true("E12- ... and not before it", 1.5 < time.monotonic() - t0 < 6)
finally:
    for p in procs:
        p.kill()
        p.wait(5)
    T.cleanup(sockdir)


# ── targeted mutation (plan §9) ─────────────────────────────────────────────────────────────────────────────────────────
def decision_failures(mod):
    """The decision checks against a (possibly mutated) relay module: the number of failed expectations."""
    bad = 0

    def expect(got, want):
        nonlocal bad
        if got != want:
            bad += 1

    def head(t):
        try:
            return mod.parse_head(t, frozenset([HOST]))
        except mod.Reject as r:
            return (r.status, r.reason)

    def sni(b):
        try:
            return mod.clienthello_sni(b)
        except mod.Reject as r:
            return "reject:" + r.reason

    def vet(a):
        try:
            return mod.vet_addresses(a)
        except mod.Reject as r:
            return r.reason
    expect(head(b"CONNECT api.example.com:443 HTTP/1.1"), HOST)
    expect(head(b"CONNECT other.example.org:443 HTTP/1.1"), (403, "host_denied"))
    expect(head(b"CONNECT api.example.com:80 HTTP/1.1"), (403, "port_denied"))
    expect(head(b"CONNECT 1.1.1.1:443 HTTP/1.1"), (403, "ip_literal"))
    expect(head(b"CONNECT api.example.com:443 HTTP/1.1\r\nContent-Length: 1"), (400, "body_header"))
    expect(head(b"CONNECT api.example.com:443 HTTP/1.1\r\nX: " + b"a" * mod.HEAD_MAX), (400, "head_invalid"))
    expect(head(b"GET http://x/ HTTP/1.1"), (405, "method"))
    expect(sni(records(handshake(ch_body()))), HOST)
    expect(sni(records(handshake(ch_body()), ctype=23)), "reject:ch_not_handshake")
    expect(sni(records(handshake(ch_body(exts=[sni_ext(HOST.encode()), (0xFE0D, b"\x00")])))), "reject:ech")
    expect(sni(records(handshake(ch_body(exts=[(10, b"\x00"), (10, b"\x00"), sni_ext(HOST.encode())])))), "reject:ch_duplicate_extension")
    expect(sni(records(handshake(ch_body(exts=[sni_ext(HOST.encode(), OTHER.encode())])))), "reject:sni_not_single_host_name")
    expect(sni(records(b"\x01\x00\x40\x00" + b"\x00" * 100)), "reject:ch_length")
    expect(mod.sni_matches(OTHER, HOST), False)
    expect(mod.sni_matches(HOST, HOST), True)
    for a in ("10.0.0.1", "169.254.169.254", "::ffff:1.1.1.1", "64:ff9b::101:101", "2002:101:101::1", "::1.1.1.1", "2001:10::1",
              "100.64.0.1", "fd7a:115c:a1e0::1"):
        expect(mod.address_allowed(a), False)
    for a in ("::ffff:1.1.1.1", "64:ff9b::101:101", "2002:101:101::1", "::1.1.1.1", "10.0.0.1", "::ffff:0:101:101", "3fff::1", "5f00::1"):
        expect(mod.in_forbidden_ranges(ipaddress.ip_address(a)), True)
    expect(mod.address_allowed("1.1.1.1"), True)
    expect(vet(["1.1.1.1", "10.0.0.1"]), "forbidden_address")
    expect(vet(["1.1.1.1"]), ["1.1.1.1"])
    rl = mod.Relay([HOST], resolver=lambda h: ["1.1.1.1"], connector=None, max_conn=1)
    p1, p2 = socket.socketpair(), socket.socketpair()
    expect((rl.admit(p1[1]), rl.admit(p2[1])), (True, False))
    for s in p1 + p2:
        s.close()
    return bad


MUTANTS = [
    ('"3fff::/20", ', ''),
    ('"5f00::/16", ', ''),
    ('"::ffff:0:0:0/96", ', ''),
    ('"64:ff9b::/96", ', ''),
    ('"2002::/16", ', ''),
    ('"::/96", ', ''),
    ('"::ffff:0:0/96", ', ''),
    ('if in_forbidden_ranges(addr):', 'if False:'),
    ('return any(addr in n for n in nets)', 'return False'),
    ('return bool(addr.is_global) and not addr.is_multicast', 'return True'),
    ('if not all(address_allowed(a) for a in out):', 'if not any(address_allowed(a) for a in out):'),
    ('if canon is None or canon not in allowed:', 'if canon is None:'),
    ('if int(port) not in PORTS:', 'if False:'),
    ('if host.startswith("[") or _is_ip(host):', 'if False:'),
    ('if name in (b"content-length", b"transfer-encoding"):', 'if False:'),
    ('if len(head) > HEAD_MAX or b"\\0" in head:', 'if b"\\0" in head:'),
    ('if m.group(1) != b"CONNECT":', 'if False:'),
    ('return canonical_host(sni) == host', 'return True'),
    ('if etype == ECH_EXT:', 'if False:'),
    ('if etype in seen:', 'if False:'),
    ('if len(names) != 1 or names[0][0] != 0:', 'if False:'),
    ('if ctype != 22:', 'if False:'),
    ('if body_len > CH_MAX - 4 or body_len < 38:', 'if body_len < 38:'),
    ('if self.conns.acquire(blocking=False):', 'if True:'),
]
original = open(RELAY_PATH, encoding="utf-8").read()
C.check("mutation: the unmutated relay passes every decision check", decision_failures(R), 0)
for i, (old, new) in enumerate(MUTANTS):
    if original.count(old) != 1:
        C.check("mutation %d: its target occurs exactly once in the relay (%s)" % (i, old[:50]), original.count(old), 1)
        continue
    path = os.path.join(ROOT, "mutant%d.py" % i)
    with open(path, "w", encoding="utf-8") as f:
        f.write(original.replace(old, new))
    spec = importlib.util.spec_from_file_location("egress_mutant_%d" % i, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    C.true("mutation %d is killed: %s -> %s" % (i, old[:48], new[:24]), decision_failures(mod) > 0)

def _reject_of(fn):
    try:
        fn()
    except R.Reject as e:
        return (e.status, e.reason)
    return None


print("# the default resolver: the absolute name, one lookup, bounded (review finding 6)")
_asked = []
_real_gai = R.socket.getaddrinfo


def _fake_gai(host, port, fam=0, typ=0, *a):
    _asked.append((host, port))
    if host == "slow.example.":
        time.sleep(0.5)
    if host == "fail.example.":
        raise OSError("no name")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.9", port))]


R.socket.getaddrinfo = _fake_gai
try:
    C.check("the resolver asks for the ABSOLUTE name (no search-domain expansion), port 443, once", (R.default_resolver("api.anthropic.com"), _asked),
            (["203.0.113.9"], [("api.anthropic.com.", 443)]))
    C.check("a failed lookup is an empty answer (the relay then refuses)", R.default_resolver("fail.example"), [])
    C.check("a lookup past its bound is a 502 resolve_timeout", _reject_of(lambda: R.default_resolver("slow.example", timeout=0.05)), (502, "resolve_timeout"))
    sem = threading.BoundedSemaphore(1)
    sem.acquire()
    C.check("no free resolver slot is a 503 resolver_busy, and nothing is asked", (_reject_of(lambda: R.default_resolver("api.anthropic.com", slots=sem)), len(_asked)),
            ((503, "resolver_busy"), 3))
finally:
    R.socket.getaddrinfo = _real_gai

print("# the image definitions WF-008C adds (prepared files, pinned; nothing is built here)")
import hashlib  # noqa: E402
from forgeworker import images as IMG  # noqa: E402
_REPO = T.repo_root()
for _d, _user in (("egress-image", "10002:10002"), ("worker-image-gate", "10001:10001"), ("worker-image-claude", "10001:10001")):
    _dir = os.path.join(_REPO, "adapters", _d)
    _defn = IMG.load_definition(os.path.join(_dir, "definition.json"))
    with open(os.path.join(_dir, "Dockerfile"), "rb") as _f:
        _df = _f.read()
    C.check("%s: definition.json pins its Dockerfile" % _d, hashlib.sha256(_df).hexdigest(), _defn.dockerfile_sha256)
    if _d == "worker-image-claude":     # §7.7: derived on the node FROM the published worker, never from the base image
        with open(os.path.join(_REPO, "adapters", "worker-image-gate", "definition.json"), "rb") as _f:
            _gpub = json.loads(_f.read()).get("published")
        C.check("%s: its base is exactly the published worker's pin (repository, platform-manifest digest; null until published)" % _d,
                (_defn.base_image, _defn.base_image_digest),
                (None, None) if _gpub is None else (_gpub["repository"], _gpub["manifest_digest"]))
        continue
    C.check("%s: the same digest-pinned base as the worker image" % _d, _defn.base_image_digest,
            IMG.load_definition(os.path.join(_REPO, "adapters", "worker-image", "definition.json")).base_image_digest)
    C.check("%s: runs as %s, never root" % (_d, _user), ("USER %s" % _user).encode() in _df and b"USER 0" not in _df and b"USER root" not in _df, True)
    C.check("%s: no ENTRYPOINT, CMD or VOLUME" % _d, [k for k in (b"\nENTRYPOINT", b"\nCMD", b"\nVOLUME") if k in _df], [])
with open(os.path.join(_REPO, "adapters", "worker-image", "bootstrap.py"), "rb") as _a:
    _wb = _a.read()
C.check("worker-image-claude ships no bootstrap of its own: it inherits the published worker's (§7.7)",
        os.path.exists(os.path.join(_REPO, "adapters", "worker-image-claude", "bootstrap.py")), False)
with open(os.path.join(_REPO, "adapters", "worker-image-gate", "bootstrap.py"), "rb") as _g:
    C.check("worker-image-gate (the published worker) ships the worker image's bootstrap, byte for byte", _g.read() == _wb, True)
# integration.md §7.6: the published worker carries no harness (the Claude Code binary is never published)
with open(os.path.join(_REPO, "adapters", "worker-image-gate", "Dockerfile"), "rb") as _f:
    _gdf = _f.read()
C.check("worker-image-gate: no harness (no lock file, no harness label or install, no npm or registry tarball), arm64 only",
        (os.path.exists(os.path.join(_REPO, "adapters", "worker-image-gate", "harness.lock.json")),
         [k for k in (b"org.wellforge.harness", b"WF_HARNESS", b"/usr/local/bin/claude", b"registry.npmjs.org", b"npm ", b"nodejs")
          if k in _gdf.split(b"\nFROM ", 1)[1]], b'test "$(uname -m)" = aarch64' in _gdf),
        (False, [], True))
import json as _json_mod  # noqa: E402
_wjson = {n: _json_mod.loads(open(os.path.join(_REPO, "adapters", n, "definition.json"), "rb").read())
          for n in ("worker-image", "worker-image-gate")}
C.check("worker-image-gate: the worker contract's packages, user, bootstrap path and base, identical to adapters/worker-image",
        [{k: _wjson[n][k] for k in ("packages", "user", "bootstrap_path", "base_image", "base_image_digest")} for n in ("worker-image-gate",)],
        [{k: _wjson["worker-image"][k] for k in ("packages", "user", "bootstrap_path", "base_image", "base_image_digest")}])
with open(os.path.join(_REPO, "adapters", "worker-image-claude", "Dockerfile"), "rb") as _f:
    _df = _f.read()
_body = b"\n".join(ln for ln in _df.split(b"\n") if not ln.startswith(b"#"))
C.check("worker-image-claude (§7.7): FROM the published worker by build argument, no RUN, no fetch, no npm; the verified binary "
        "copied unmodified to /usr/local/bin/claude; updates disabled",
        (_body.count(b"\nFROM ") + _body.startswith(b"FROM "), b"FROM ${WF_BASE_REF}" in _body, b"RUN " in _body,
         [k for k in (b"curl", b"wget", b"urllib", b"npm", b"registry.npmjs.org", b"ADD ", b"--chmod") if k in _body],
         b"COPY claude /usr/local/bin/claude" in _body, b"DISABLE_AUTOUPDATER=1" in _body, b"DISABLE_UPDATES=1" in _body),
        (1, True, False, [], True, True, True))
import json as _json  # noqa: E402
with open(os.path.join(_REPO, "adapters", "worker-image-claude", "harness.lock.json"), "rb") as _f:
    _lock = _json.loads(_f.read())
_hpin = IMG.harness_pin(_wdef_c := IMG.load_definition(os.path.join(_REPO, "adapters", "worker-image-claude", "definition.json")))
C.check("harness.lock.json: the OFFICIAL distribution, an exact version, linux-arm64, the signed manifest and the binary pinned",
        (_lock["schema"], _lock["harness"], _lock["distribution"], bool(__import__("re").match(r"^\d+\.\d+\.\d+$", _lock["version"])),
         _lock["platform"], _lock["install"]["modified"], _lock["cross_reference"]["npm"]["used"]),
        (2, "claude-code", "official", True, "linux-arm64", False, False))
C.check("harness.lock.json and definition.json `harness` pin the same release (the definition is what the node enforces)",
        (_lock["version"], _lock["platform"], _lock["binary"]["sha256"], _lock["binary"]["size"], _lock["manifest"]["sha256"],
         _lock["signing"]["fingerprint"]),
        (_hpin["version"], _hpin["platform"], _hpin["binary_sha256"], _hpin["binary_size"], _hpin["manifest_sha256"],
         _hpin["signing_fingerprint"]))
C.check("harness.lock.json: its URLs are the official distribution's, for the pinned version and platform",
        (_lock["signing"]["key_url"], _lock["manifest"]["url"], _lock["manifest"]["signature_url"], _lock["binary"]["url"]),
        ("https://downloads.claude.ai/keys/claude-code.asc",
         "https://downloads.claude.ai/claude-code-releases/%s/manifest.json" % _hpin["version"],
         "https://downloads.claude.ai/claude-code-releases/%s/manifest.json.sig" % _hpin["version"],
         "https://downloads.claude.ai/claude-code-releases/%s/%s/claude" % (_hpin["version"], _hpin["platform"])))
C.check("harness.lock.json: the pinned signing key is the fingerprint the official docs publish",
        _lock["signing"]["fingerprint"], "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE")
C.check("harness.lock.json: the npm cross-reference names the same binary (never used to install)",
        _lock["cross_reference"]["npm"]["binary_sha256"], _lock["binary"]["sha256"])
_edef = IMG.load_definition(os.path.join(_REPO, "adapters", "egress-image", "definition.json"))
C.check("the library's enforcement-image pin is adapters/egress-image/definition.json",
        (E.ENFORCEMENT_IMAGE["base_image"], E.ENFORCEMENT_IMAGE["dockerfile_sha256"], E.ENFORCEMENT_IMAGE["base_image_digest"], E.ENFORCEMENT_IMAGE["packages"]),
        (_edef.base_image, _edef.dockerfile_sha256, _edef.base_image_digest, tuple(sorted(_edef.packages))))
_wdef = IMG.load_definition(os.path.join(_REPO, "adapters", "worker-image-claude", "definition.json"))
C.check("a provenance record of the worker-image-claude definition is not an enforcement image",
        E.enforcement_provenance_ok({"dockerfile_sha256": _wdef.dockerfile_sha256, "base_image_digest": _wdef.base_image_digest,
                                      "packages": list(_wdef.packages)}), False)
C.check("the enforcement image installs exactly ca-certificates (no harness, no git, no npm)",
        IMG.load_definition(os.path.join(_REPO, "adapters", "egress-image", "definition.json")).packages, ("ca-certificates",))

# I10: under --egress-proxy the bootstrap sets fixed, non-secret values, never grants, never shadowed by a grant
import importlib.util as _ilu  # noqa: E402
import io as _io  # noqa: E402
_spec = _ilu.spec_from_file_location("wf_boot_i10", os.path.join(_REPO, "adapters", "worker-image", "bootstrap.py"))
_B = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_B)


def _boot(argv, payload):
    r, w = os.pipe()
    os.write(w, payload)
    os.close(w)
    got, err = {}, _io.StringIO()
    rc = _B.run(argv, stdin_fd=r, harden=lambda: None, execve=lambda p, a, e: got.update(e), prepare_home=lambda env: None, stderr=err)
    return rc, got, err.getvalue()


_rc, _env, _ = _boot(["--egress-proxy", "--", "/bin/sh"], b'{"ANTHROPIC_API_KEY": "wf-synthetic-not-a-key"}')
C.check("I10 under controlled egress: the fixed values are set", (_rc, _env.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"),
                                                                 _env.get("DISABLE_AUTOUPDATER"), _env.get("HTTPS_PROXY")),
        (None, "1", "1", "http://127.0.0.1:3128"))
C.check("I10 the fixed set is exactly the two values plus the proxy and the allowlist", sorted(set(_env) - set(dict(_B.ENV_ALLOWLIST)) - {"ANTHROPIC_API_KEY"}),
        sorted(["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_AUTOUPDATER", "HTTPS_PROXY", "https_proxy"]))
_rc, _env, _ = _boot(["--", "/bin/sh"], b'{}')
C.check("I10 without controlled egress nothing is added", [k for k in ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_AUTOUPDATER", "HTTPS_PROXY") if k in _env], [])
for _k in ("DISABLE_AUTOUPDATER", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"):
    _rc, _env, _err = _boot(["--egress-proxy", "--", "/bin/sh"], json.dumps({_k: "0"}).encode())
    C.check("I10 a grant can never set %s: refused, nothing executed" % _k, (_rc, _env), (_B.EXIT["reserved_name"], {}))
    C.check("I10 ... the diagnostic names the name, never a value", ("0" not in _err.replace(_k, ""), _k in _err), (True, True))

T.cleanup(ROOT)
C.done()
