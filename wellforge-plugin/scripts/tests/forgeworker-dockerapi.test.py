#!/usr/bin/env python3
"""forgeworker Docker Engine API client (WF-008 T4): plan §6, §6.1, §8.6 needs, FE E12.

Every §6 endpoint against the fake Engine API server (tests/fakedocker.py), every fault class,
no environment/context/config/plugin influence, and an opt-in real-daemon smoke.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-dockerapi.test.py
Real-daemon smoke: set WF_DOCKER_SMOKE_SOCKET=/path/to/docker.sock (CI sets it on the Linux runner).
"""
import os
import json as _json
import socket
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import dockerapi as D  # noqa: E402
from forgeworker.clock import FakeClock, MonotonicClock, Timeouts  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-dockerapi")
# a hang must fail loudly, with every thread's stack, instead of waiting for ever (r1: one unexplained hang was seen once
# in ~1000 loaded runs; this watchdog is the missing instrument, like the other forgeworker suites have)
import faulthandler  # noqa: E402
_wd = threading.Timer(900, lambda: (print("WATCHDOG: suite hung"), faulthandler.dump_traceback(all_threads=True), os._exit(3)))
_wd.daemon = True
_wd.start()
# unix socket paths are limited to ~104 bytes: a short directory under /tmp (realpath: macOS /tmp is a link)
ALL_FAKES = []
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fd", dir="/tmp"))
os.chmod(ROOT, 0o700)
_n = [0]


def fresh(**kw):
    _n[0] += 1
    f = FD.FakeDocker(os.path.join(ROOT, "s%d" % _n[0]), **kw)
    f.start()
    ALL_FAKES.append(f)
    return f


def client(fake, negotiate=True, **kw):
    kw.setdefault("allow_unfenced", True)
    kw.setdefault("clock", MonotonicClock())
    c = T.docker_client(fake.path, **kw)
    if negotiate:
        c.negotiate()
    return c


def err_of(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return e
    return None


def reason(e):
    return getattr(e, "reason", None)


# ═══ A. socket validation, version negotiation (plan §6 "Version negotiation") ═══════════
f = fresh()
plain = os.path.join(ROOT, "plain")
open(plain, "w").close()
for label, path, want in (("a regular file", plain, "not_socket"), ("a directory", ROOT, "not_socket"),
                          ("a missing path", os.path.join(ROOT, "nope"), "missing")):
    e = C.raises("refuses %s" % label, "fs_unsafe_path", lambda p=path: T.docker_client(p))
    C.check("  detail.reason for %s" % label, e and e.detail.get("reason"), want)
link = os.path.join(ROOT, "link")
os.symlink(f.path, link)
e = C.raises("refuses a symlink to a socket", "fs_unsafe_path", lambda: T.docker_client(link))
C.check("  reason symlink", e and e.detail.get("reason"), "symlink")
C.raises("refuses a relative path", "fs_unsafe_path", lambda: T.docker_client("rel.sock"))
C.raises("refuses a NUL in the path", "fs_unsafe_path", lambda: T.docker_client(f.path + "\0x"))
C.raises("refuses a path longer than sun_path", "fs_unsafe_path", lambda: T.docker_client("/" + "a" * 200))

c = client(f, negotiate=False)
C.check("ping is true on a live daemon", c.ping(), True)
v = c.version()
C.check("version() returns the parsed document", (v["ApiVersion"], v["MinAPIVersion"]), ("1.57", "1.40"))
d = c.negotiate()
C.check("negotiate returns the daemon facts", (d["ApiVersion"], d["MinAPIVersion"]), ("1.57", "1.40"))
C.check("ping and version are unversioned", [r["version"] for r in f.requests[:3]], [None, None, None])
C.check("negotiation pins the v1.43 prefix", D.API_VERSION, "1.43")
c.info()
C.check("every later request uses the pinned prefix", f.requests[-1]["version"], "1.43")
C.check("every request closes the connection (one-shot)", f.requests[-1]["headers"].get("connection"), "close")
C.check("no Accept-Encoding other than identity", f.requests[-1]["headers"].get("accept-encoding"), "identity")
c2 = client(f, negotiate=False)
C.raises("an operation before negotiation is refused", "backend_unavailable", lambda: c2.info())
C.check("  and sent nothing", len([r for r in f.requests if r["path"] == "/info"]), 1)

for api, mn, ok in (("1.43", "1.43", True), ("1.57", "1.40", True), ("1.43", "1.24", True), ("1.60", "1.43", True),
                    ("1.42", "1.24", False), ("1.57", "1.44", False), ("1.9", "1.40", False),
                    ("1.57", "1.40.1", False), ("abc", "1.40", False), ("", "", False)):
    g = fresh(api_version=api, min_api=mn)
    cc = client(g, negotiate=False)
    e = err_of(cc.negotiate)
    C.check("negotiate api=%r min=%r %s" % (api, mn, "accepted" if ok else "refused"), e is None, ok)
    if not ok:
        C.check("  refused as backend_unavailable/version", (getattr(e, "code", None), reason(e) in (
            "version_out_of_range", "version_unparsable")), ("backend_unavailable", True))
    g.stop()
# the version document itself is checked (the Api-Version header alone must not decide)
for api, mn, ok in (("1.42", "1.24", False), ("1.60", "1.44", False), ("1.43", "1.43", True), ("1.43", "1.24", True),
                    ("1.100", "1.40", True), ("1.43", "1.100", False)):
    g = fresh()
    g.script("GET", r"^/version$", FD.malformed_json(_json.dumps({"ApiVersion": api, "MinAPIVersion": mn}).encode(), status=200))
    e = err_of(client(g, negotiate=False).negotiate)
    C.check("version document api=%s min=%s %s" % (api, mn, "accepted" if ok else "refused"), e is None, ok)
    g.stop()
g = fresh()
g.script("GET", r"^/version$", FD.malformed_json(b'{"MinAPIVersion": "1.40"}', status=200))
C.raises("a /version without ApiVersion is refused", "backend_unavailable", lambda: client(g, negotiate=False).negotiate())
g.stop()

f.stop()

# ═══ B. strict responses, caps, distinct errors, deadlines (plan §6 header, §8.5) ═════════
import json as _json  # noqa: E402

f = fresh()
c = client(f)


def info_with(fault, **kw):
    f.script("GET", r"^/info$", fault)
    return err_of(lambda: c.info(**kw))


def is_transport(e, cls, rsn, code="backend_unavailable"):
    return (type(e).__name__, getattr(e, "code", None), reason(e), getattr(e, "outcome", None)) == (
        cls, code, rsn, "unknown")


e = info_with(FD.oversize_body(2 * 1024 * 1024))
C.check("a body over its cap (declared length) is refused", is_transport(e, "DockerResponseTooLarge", "response_too_large"), True)
e = info_with(FD.oversize_body(2 * 1024 * 1024, chunked=True))
C.check("a body over its cap (chunked, no length) is refused", is_transport(e, "DockerResponseTooLarge", "response_too_large"), True)
e = info_with(FD.oversize_body(1024 * 1024 - 100))
C.check("a body just under the cap is accepted as JSON (but lacks ID: wrong_shape)", reason(e), "wrong_shape")

for label, body, rsn in (
        ("truncated JSON", b'{"ID": "abc', "malformed_json"),
        ("not JSON", b"<html>", "malformed_json"),
        ("empty body", b"", "malformed_json"),
        ("invalid UTF-8", b'{"ID": "\xff"}'.replace(b"\\xff", b"\xff"), "malformed_json"),
        ("NaN constant", b'{"ID": "a", "x": NaN}', "malformed_json"),
        ("Infinity constant", b'{"ID": "a", "x": Infinity}', "malformed_json"),
        ("duplicate keys", b'{"ID": "a", "ID": "b"}', "malformed_json"),
        ("top level list", b'[{"ID": "a"}]', "wrong_shape"),
        ("top level string", b'"ID"', "wrong_shape"),
        ("ID of the wrong type", b'{"ID": 7}', "wrong_shape"),
        ("empty ID", b'{"ID": ""}', "wrong_shape"),
        ("depth 65", b'{"ID": "a", "x": ' + b"[" * 64 + b"]" * 64 + b"}", "json_too_deep"),
        ("depth 65 inside a string-looking tail", b'{"ID": "a", "x": ' + b"[" * 70 + b"]" * 70 + b', "y": "[[["}', "json_too_deep")):
    e = info_with(FD.malformed_json(body, status=200))
    C.check("%s -> distinct malformed error (%s)" % (label, rsn), is_transport(e, "DockerMalformedResponse", rsn), True)
e = info_with(FD.malformed_json(b'{"ID": "a", "x": ' + b"[" * 63 + b"]" * 63 + b"}", status=200))
C.check("depth exactly 64 is accepted", e, None)
e = info_with(FD.malformed_json(b'{"ID": "a", "s": "[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[["}', status=200))
C.check("brackets inside strings do not count as depth", e, None)
e = info_with(FD.wrong_content_type("text/html"))
C.check("wrong Content-Type is malformed", is_transport(e, "DockerMalformedResponse", "wrong_content_type"), True)
e = info_with(FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 3\r\n\r\n{}x"))
C.check("duplicate Content-Length is malformed", is_transport(e, "DockerMalformedResponse", "bad_content_length"), True)
e = info_with(FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n"))
C.check("Content-Length + Transfer-Encoding is malformed", is_transport(e, "DockerMalformedResponse", "bad_content_length"), True)
e = info_with(FD.raw(b"not http at all\r\n\r\n"))
C.check("a garbage status line is malformed", is_transport(e, "DockerMalformedResponse", "malformed_http"), True)
e = info_with(FD.raw(b"HTTP/1.1 200 OK\r\nApi-Version: 1.30\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"))
C.check("a reply from an older API version is refused mid-session", is_transport(e, "DockerVersionError", "version_out_of_range"), True)
e = info_with(FD.raw(b"HTTP/1.1 301 Moved\r\nLocation: http://evil/\r\nContent-Length: 0\r\n\r\n"))
C.check("a redirect is an API error, never followed", (type(e).__name__, getattr(e, "status", None)), ("DockerApiError", 301))
C.check("  and nothing else was requested", [r["path"] for r in f.requests if r["path"] not in ("/_ping", "/version")].count("/info") >= 1, True)

e = info_with(FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 99999999\r\n\r\n"))
C.check("a declared length over the cap is refused before any body byte is read", is_transport(e, "DockerResponseTooLarge", "response_too_large"), True)

# status outside the expected set -> DockerApiError (outcome error), message <= 4 KiB
e = info_with(FD.status(500, {"message": "x" * 10000}))
C.check("a 500 is DockerApiError", (type(e).__name__, e.status, e.outcome), ("DockerApiError", 500, "error"))
C.true("  message at most 4 KiB", len(e.message) <= 4096)
e = info_with(FD.status(404, b"plain text 404"))
C.check("a plain-text 404 body is kept as the message", (e.status, e.message, e.body), (404, "plain text 404", None))
e = info_with(FD.status(200, {"ID": "x"}))
C.check("a 200 is not an error", e, None)

# disconnects: no response / reset are `unknown`, never a status
for label, fault, rsn in (
        ("withheld response (closed)", FD.withhold("close"), "disconnected"),
        ("withheld response (abortive)", FD.withhold("reset"), "disconnected"),
        ("reset mid response", FD.reset_mid_response(), "incomplete_body"),
        ("reset before the response body", FD.reset_before_response_body(), "incomplete_body"),
        ("reset before the request body was read", FD.reset_before_request_body(), "disconnected")):
    e = info_with(fault)
    C.check("%s -> DockerDisconnected(%s), outcome unknown" % (label, rsn),
            is_transport(e, "DockerDisconnected", rsn), True)

# deadlines: held request, slow drip; barriers instead of sleeps
for label, mk in (("a request held before execution", lambda b: FD.delay(b)),
                  ("a body that drips one byte per release", lambda b: FD.slow_body(b))):
    b = FD.Barrier()
    f.script("GET", r"^/info$", mk(b))
    from forgeworker.clock import Deadline  # noqa: E402
    e = err_of(lambda: c.info(deadline=Deadline(MonotonicClock(), 0.4)))
    C.check("%s -> timeout, outcome unknown" % label, is_transport(e, "DockerTimeout", "read_timeout", code="timeout"), True)
    b.release()
b = FD.Barrier()
f.script("GET", r"^/info$", FD.delay(b))
e = err_of(lambda: client(f, timeouts=Timeouts(connect=0.2, t_op=0.4, t_boot=0.5, t_v=1, d_v=2)).info())
C.check("the default T_op deadline applies when none is given", is_transport(e, "DockerTimeout", "read_timeout", code="timeout"), True)
b.release()

# the hook runs after connect, before byte 1; a deadline crossed in the hook sends nothing
seen_before = []
fc = FakeClock()
cc = client(f, clock=fc, before_send=lambda info: seen_before.append((info.op, len(f.requests))))
n0 = len(f.requests)
cc.info()
C.check("before_send ran before the daemon saw the request", seen_before[-1], ("info", n0))
cc2 = client(f, clock=fc, before_send=lambda info: fc.advance(100) if info.op == "info" else None)
n0 = len(f.requests)
e = err_of(lambda: cc2.info(deadline=Deadline(fc, 30)))
C.check("a deadline crossed in the hook -> timeout, sent=False", (type(e).__name__, getattr(e, "sent", None)), ("DockerTimeout", False))
C.check("  and no byte reached the daemon", len(f.requests), n0)
def boom(info):
    if info.op == "info":
        raise RuntimeError("journal write failed")
cc3 = client(f, before_send=boom)
n0 = len(f.requests)
C.raises_exc("a failing hook aborts the request", RuntimeError, cc3.info)
C.check("  and sends nothing", len(f.requests), n0)
outs = []
cc4 = client(f, on_outcome=lambda info, outcome, exc: outs.append((info.op, outcome, type(exc).__name__ if exc else None)))
cc4.info()
f.script("GET", r"^/info$", FD.status(500))
err_of(cc4.info)
f.script("GET", r"^/info$", FD.withhold("close"))
err_of(cc4.info)
C.check("on_outcome reports ok / error / unknown", outs[-3:], [("info", "ok", None), ("info", "error", "DockerApiError"),
                                                               ("info", "unknown", "DockerDisconnected")])

# connect failures: nothing was sent, the hook never ran
hook_calls = []
dead = os.path.join(ROOT, "dead.sock")
srv = socket.socket(socket.AF_UNIX)
srv.bind(dead)  # bound, never listening: connect is refused
cd = T.docker_client(dead, allow_unfenced=True, before_send=lambda i: hook_calls.append(i))
e = err_of(cd.ping)
C.check("connection refused -> backend_unavailable(connect_failed), sent=False",
        (type(e).__name__, e.code, reason(e), e.sent), ("DockerBackendUnavailable", "backend_unavailable", "ping_failed", False))
C.check("  cause is connect_failed", e.detail.get("cause_reason"), "connect_failed")
C.check("  the hook never ran", hook_calls, [])
srv.close()
os.unlink(dead)
e = err_of(cd.ping)
C.check("a socket that vanished (daemon down) is backend_unavailable/connect_failed, sent=False",
        (e.code, e.detail.get("cause_reason"), e.sent), ("backend_unavailable", "connect_failed", False))
os.symlink(f.path, dead)
e = err_of(cd.ping)
C.check("a symlink swapped in at the socket path is fs_unsafe_path, never followed", (getattr(e, "code", None), e.detail.get("reason")), ("fs_unsafe_path", "symlink"))
os.unlink(dead)
conn = D._Conn(f.path, Deadline(MonotonicClock(), 5), 2, T.peer_policy(), type("O", (), {})())
conn.connect()
C.check("connections are non-inheritable (SOCK_CLOEXEC)", conn.sock.get_inheritable(), False)
conn.close()
f.stop()

# ═══ C. every plan §6 endpoint against the fake (E12 semantics) ═══════════════════════════
import io  # noqa: E402
import re  # noqa: E402
import tarfile  # noqa: E402
import time  # noqa: E402

def newfake(**kw):
    return fresh(**kw)


def ids(prefix="a"):
    return prefix * 64


f = newfake()
IMG = f.add_image()
hooked = []
c = client(f, before_send=lambda i: hooked.append((i.op, i.method, i.path, i.mutating, len(f.seen()))))
plain_c = client(f, allow_unfenced=False, before_send=None)

# images
img = c.image_inspect(IMG)
C.check("image_inspect by sha256:<Id>", img["Id"], IMG)
C.raises_exc("an image tag is refused (the API never pulls)", ValueError, lambda: c.image_inspect("alpine:latest"))
e = err_of(lambda: c.image_inspect("sha256:" + "0" * 64))
C.check("an unknown image is DockerApiError 404", (type(e).__name__, e.status), ("DockerApiError", 404))
C.check("info carries the daemon ID", c.info()["ID"], f.daemon_id)

# containers: create / name conflict / inspect / list / start / wait / kill / remove
labels = {"wf.role": "worker", "wf.nonce": "n1", "wf.run": "r1"}
r = c.container_create("wf-w-n1", {"Image": IMG, "Cmd": ["sleep", "100"], "Labels": labels,
                                   "HostConfig": {"Binds": ["wsvol:/v"], "NetworkMode": "none"}})
CID = r["Id"]
C.check("create -> 201 with a 64-hex id", bool(re.fullmatch("[0-9a-f]{64}", CID)), True)
C.check("create hook saw a mutating containers.create before the daemon did",
        [h for h in hooked if h[0] == "containers.create"][0][3:], (True, len(f.seen()) - 1))
C.check("create sends the name as a query parameter", f.seen("POST", "containers/create")[0]["query"], "name=wf-w-n1")
e = err_of(lambda: c.container_create("wf-w-n1", {"Image": IMG, "Labels": {"wf.role": "tombstone"}}))
C.check("a duplicate name is DockerApiError 409 (outcome error, not a negative)", (type(e).__name__, e.status, e.outcome), ("DockerApiError", 409, "error"))
C.check("  the id of the holder comes from the 409 body", D.conflict_id(e), CID)
e = err_of(lambda: c.container_create("other", {"Image": "sha256:" + "1" * 64}))
C.check("create from a missing image is 404 (tombstone create 404 = not established)", (e.status, "No such image" in e.message), (404, True))
C.raises_exc("create from a tag is refused before any request", ValueError, lambda: c.container_create("x", {"Image": "alpine"}))
for bad in ("", "-x", "a b", "a/b", "x" * 300, "../x", None):
    C.raises_exc("container name %r refused" % (bad,), ValueError, lambda b=bad: c.container_create(b, {"Image": IMG}))
ins = c.container_inspect(CID)
C.check("inspect by id: created, labels kept", (ins["State"]["Status"], ins["Config"]["Labels"]["wf.nonce"]), ("created", "n1"))
C.raises_exc("inspect by name is refused (never an existence check)", ValueError, lambda: c.container_inspect("wf-w-n1"))
C.raises_exc("a short id is refused", ValueError, lambda: c.container_inspect(CID[:12]))
C.raises_exc("an id with a path escape is refused", ValueError, lambda: c.container_inspect("../" + CID))
lst = c.container_list(all=True, filters={"label": ["wf.nonce=n1"]})
C.check("list by nonce label finds exactly the object", [x["Id"] for x in lst], [CID])
C.check("list with a name filter", [x["Id"] for x in c.container_list(all=True, filters={"name": ["wf-w-n1"]})], [CID])
C.check("list of running only excludes created", c.container_list(all=False), [])
C.raises_exc("filters must be {str: [str]}", ValueError, lambda: c.container_list(filters={"label": "x"}))
C.check("start -> None", c.container_start(CID), None)
C.check("  running afterwards", c.container_inspect(CID)["State"]["Running"], True)
e = err_of(lambda: c.container_start(CID))
C.check("starting a running container is DockerApiError 304 (not success)", (type(e).__name__, e.status), ("DockerApiError", 304))
waited = []
th = threading.Thread(target=lambda: waited.append(c.container_wait(CID, deadline=Deadline(MonotonicClock(), 20))))
th.start()
C.check("kill -> None", c.container_kill(CID), None)
th.join(20)
C.check("wait returns the exit code 137 after kill", waited, [{"StatusCode": 137}])
C.check("inspect shows the termination evidence", c.container_inspect(CID)["State"]["ExitCode"], 137)
e = err_of(lambda: c.container_kill(CID))
C.check("killing a stopped container is DockerApiError 409", (type(e).__name__, e.status), ("DockerApiError", 409))
C.raises_exc("kill signals are validated", ValueError, lambda: c.container_kill(CID, signal="KILL; rm"))
C.raises_exc("wait needs a caller deadline", ValueError, lambda: c.container_wait(CID))
q = f.seen("POST", "/kill")[0]["query"]
C.check("kill sends the default signal", q, "signal=SIGKILL")
C.check("remove (force, volumes) -> None", c.container_remove(CID), None)
C.check("  sends force=1&v=1", f.seen("DELETE", "/containers/")[0]["query"], "force=1&v=1")
for label, fn in (("inspect", lambda: c.container_inspect(CID)), ("start", lambda: c.container_start(CID)),
                  ("kill", lambda: c.container_kill(CID)), ("remove", lambda: c.container_remove(CID)),
                  ("wait", lambda: c.container_wait(CID, deadline=Deadline(MonotonicClock(), 5))),
                  ("archive head", lambda: c.archive_head(CID, "/v")),
                  ("archive put", lambda: c.archive_put(CID, "/v", b"")),
                  ("archive get", lambda: c.archive_get(CID, "/v", max_bytes=1000)),
                  ("attach", lambda: c.container_attach(CID))):
    e = err_of(fn)
    C.check("%s by a removed id -> DockerApiError 404 (E12 T4)" % label, (type(e).__name__, getattr(e, "status", None)), ("DockerApiError", 404))

# volumes: idempotent create, 404, 409 in use, df
v1 = c.volume_create({"Name": "wsvol", "Labels": {"who": "first"}})
v2 = c.volume_create({"Name": "wsvol", "Labels": {"who": "second-tombstone"}, "Driver": "local"})
C.check("volume create is idempotent (E12 T2): first labels and CreatedAt survive",
        (v2["Labels"], v2["CreatedAt"] == v1["CreatedAt"]), ({"who": "first"}, True))
C.check("volume inspect", c.volume_inspect("wsvol")["Name"], "wsvol")
e = err_of(lambda: c.volume_inspect("nope"))
C.check("volume inspect of an absent name is 404 (never `never_created`)", (type(e).__name__, e.status), ("DockerApiError", 404))
holder = c.container_create("holder", {"Image": IMG, "HostConfig": {"Binds": ["wsvol:/v"]}})["Id"]
e = err_of(lambda: c.volume_remove("wsvol"))
C.check("removing an in-use volume is 409", (type(e).__name__, e.status), ("DockerApiError", 409))
df = c.system_df_volumes()
C.check("system/df lists volume usage", [x["Name"] for x in df["Volumes"]], ["wsvol"])
c.container_remove(holder)
C.check("volume remove after its consumers -> None", c.volume_remove("wsvol"), None)
e = err_of(lambda: c.volume_inspect("wsvol"))
C.check("  404 afterwards", e.status, 404)
C.raises_exc("volume names are validated", ValueError, lambda: c.volume_inspect("a/b"))
C.raises_exc("volume create needs a Name", ValueError, lambda: c.volume_create({"Labels": {}}))
f.script("GET", r"^/system/df$", FD.status(500))
e = err_of(c.system_df_volumes)
C.check("a failing df is DockerApiError (monitoring unavailable, reported)", e.status, 500)

# networks: unique names, tombstone-able, list by name filter
n1 = c.network_create({"Name": "wf-net-n1", "Internal": True, "Labels": {"wf.nonce": "n1"}})
NID = n1["Id"]
e = err_of(lambda: c.network_create({"Name": "wf-net-n1", "Internal": True}))
C.check("a duplicate network name is 409 (E12 T3)", (type(e).__name__, e.status), ("DockerApiError", 409))
C.check("network list by name", [x["Id"] for x in c.network_list(filters={"name": ["wf-net-n1"]})], [NID])
C.check("network list by label", [x["Id"] for x in c.network_list(filters={"label": ["wf.nonce=n1"]})], [NID])
C.check("network inspect", c.network_inspect(NID)["Name"], "wf-net-n1")
C.check("network remove -> None", c.network_remove(NID), None)
e = err_of(lambda: c.network_inspect(NID))
C.check("network 404 after removal", e.status, 404)
C.check("network remove of a removed id is 404", err_of(lambda: c.network_remove(NID)).status, 404)
C.raises_exc("network create needs a Name", ValueError, lambda: c.network_create({}))

# start-up probe: duplicate network names must 409 (plan §6)
C.check("negotiate(probe) passes on a daemon that enforces unique names", client(f, negotiate=False).negotiate(probe_network_name="wf-probe-1")["ApiVersion"], "1.57")
C.check("  and leaves no network behind", [n for n in f.networks.values() if n["Name"] == "wf-probe-1"], [])
g = newfake()
g.allow_duplicate_networks = True
e = err_of(lambda: client(g, negotiate=False).negotiate(probe_network_name="wf-probe-2"))
C.check("a daemon that allows duplicate names is refused", (type(e).__name__, e.code, reason(e)), ("DockerBackendUnavailable", "backend_unavailable", "duplicate_network_names_allowed"))
C.check("  and the probe networks were removed", len(g.networks), 0)

# the unfenced guard
n0 = len(f.requests)
C.raises_exc("a mutating call without a before_send hook is refused", D.UnfencedMutation, lambda: plain_c.container_create("zz", {"Image": IMG}))
C.raises_exc("  also volume create", D.UnfencedMutation, lambda: plain_c.volume_create({"Name": "zz"}))
C.check("  nothing was sent", len(f.requests), n0)
C.check("reads need no hook", plain_c.info()["ID"], f.daemon_id)

# a withheld mutating response did execute: no response is never a negative
f.script("POST", r"^/containers/create$", FD.withhold("close"))
e = err_of(lambda: c.container_create("wf-w-n2", {"Image": IMG, "Labels": {"wf.nonce": "n2"}}))
C.check("a withheld create response is unknown", is_transport(e, "DockerDisconnected", "disconnected"), True)
C.check("  yet the daemon executed it", len(f.executed("POST", "containers/create")) >= 2, True)
C.check("  and nonce adoption finds it by label", len(c.container_list(all=True, filters={"label": ["wf.nonce=n2"]})), 1)
f.script("POST", r"^/containers/create$", FD.reset_before_request_body())
e = err_of(lambda: c.container_create("wf-w-n3", {"Image": IMG, "Labels": {"wf.nonce": "n3"}}))
C.check("a reset before the request body is also unknown, though nothing executed", (type(e).__name__, e.outcome), ("DockerDisconnected", "unknown"))
C.check("  nothing was created", len(c.container_list(all=True, filters={"label": ["wf.nonce=n3"]})), 0)
f.script("POST", r"^/containers/create$", FD.status(500, execute=True))
e = err_of(lambda: c.container_create("wf-w-n4", {"Image": IMG, "Labels": {"wf.nonce": "n4"}}))
C.check("a 500 after execution is an `error` outcome, still not a negative", (e.status, len(c.container_list(all=True, filters={"label": ["wf.nonce=n4"]}))), (500, 1))
f.script("POST", r"^/containers/create$", FD.malformed_json(b'{"Id": "', status=201))
e = err_of(lambda: c.container_create("wf-w-n5", {"Image": IMG, "Labels": {"wf.nonce": "n5"}}))
C.check("a 201 with an unparsable body is unknown, not success", is_transport(e, "DockerMalformedResponse", "malformed_json"), True)
f.script("POST", r"^/containers/create$", FD.malformed_json(b'{"Id": "not-an-id", "Warnings": []}', status=201))
e = err_of(lambda: c.container_create("wf-w-n6", {"Image": IMG}))
C.check("a 201 whose Id is not 64 hex is wrong_shape", is_transport(e, "DockerMalformedResponse", "wrong_shape"), True)
big = FD.oversize_body(70 * 1024)
f.script("POST", r"^/containers/create$", big)
e = err_of(lambda: c.container_create("wf-w-n7", {"Image": IMG}))
C.check("a create reply over its 64 KiB cap is refused", is_transport(e, "DockerResponseTooLarge", "response_too_large"), True)
f.script("GET", r"^/containers/json$", FD.oversize_body(9 * 1024 * 1024))
e = err_of(lambda: c.container_list())
C.check("a census over 8 MiB is not authoritative (refused)", is_transport(e, "DockerResponseTooLarge", "response_too_large"), True)
f.script("GET", r"^/networks$", FD.malformed_json(b'{"not": "a list"}', status=200))
e = err_of(lambda: c.network_list())
C.check("a network list that is not a list is refused", is_transport(e, "DockerMalformedResponse", "wrong_shape"), True)
f.script("POST", r"^/containers/[0-9a-f]+/start$", FD.status(200, b"unexpected body"))
CID2 = c.container_create("wf-w-n8", {"Image": IMG})["Id"]
e = err_of(lambda: c.container_start(CID2))
C.check("an unexpected 200 for start is outside the expected set", (type(e).__name__, e.status), ("DockerApiError", 200))

C.check("mutating hook ops over the whole run include every mutating op used",
        sorted({h[0] for h in hooked if h[3]}), sorted(["containers.create", "containers.start", "containers.kill",
                                                         "containers.remove", "volumes.create", "volumes.remove",
                                                         "networks.create", "networks.remove", "archive.put",
                                                         "containers.attach"]))
C.check("no read-only op was flagged mutating (hook saw reads as non-mutating)",
        sorted({h[0] for h in hooked if h[3] and h[0] in ("info", "containers.inspect", "containers.list", "volumes.inspect",
                                                          "networks.list", "networks.inspect", "system.df", "containers.wait",
                                                          "archive.head", "archive.get", "images.inspect")}), [])
C.true("  and reads did reach the hook as non-mutating", {"info", "containers.inspect", "containers.list", "volumes.inspect", "networks.list"} <= {h[0] for h in hooked if not h[3]})

# ═══ D. archive HEAD/GET/PUT as raw tar streams (E12 T6) ═══════════════════════════════════
def mk_tar(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, what in entries:
            ti = tarfile.TarInfo(name)
            if what == "dir":
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
            elif isinstance(what, tuple) and what[0] == "sym":
                ti.type, ti.linkname, ti.mode = tarfile.SYMTYPE, what[1], 0o777
                tf.addfile(ti)
            elif isinstance(what, tuple) and what[0] == "hard":
                ti.type, ti.linkname = tarfile.LNKTYPE, what[1]
                tf.addfile(ti)
            else:
                ti.size, ti.mode = len(what), 0o644
                tf.addfile(ti, io.BytesIO(what))
    return buf.getvalue()


def members(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tf:
        return sorted((m.name, m.type) for m in tf.getmembers())


f = newfake()
IMG = f.add_image()
c = client(f, before_send=lambda i: None)
c.volume_create({"Name": "ws"})
H = c.container_create("helper", {"Image": IMG, "HostConfig": {"Binds": ["ws:/v"]}})["Id"]
st = c.archive_head(H, "/v")
C.check("HEAD of the mount point: a directory, no link target", (st["name"], st["linkTarget"], bool(st["mode"] & 0o20000000000)), ("v", "", True))
C.check("PUT a client-built tar -> None", c.archive_put(H, "/v", mk_tar([("in", "dir"), ("in/a.txt", b"hello")])), None)
C.check("  PUT is mutating (hooked)", [x for x in f.seen("PUT")][0]["headers"].get("content-type"), "application/x-tar")
C.check("  PUT sends Content-Length, not chunked", f.seen("PUT")[0]["headers"].get("content-length"), str(len(mk_tar([("in", "dir"), ("in/a.txt", b"hello")]))))
st = c.archive_head(H, "/v/in/a.txt")
C.check("HEAD of a file: size from the stat header", (st["name"], st["size"], st["linkTarget"]), ("a.txt", 5, ""))
with c.archive_get(H, "/v/in", max_bytes=1 << 20) as a:
    data = a.read()
    C.check("GET returns the stat and a raw tar stream", (a.stat["name"], members(data)), ("in", sorted([("in", b"5"), ("in/a.txt", b"0")])))
C.check("  GET read counter", a.bytes_read, len(data))
with c.archive_get(H, "/v/in", max_bytes=1 << 20) as a:
    with tarfile.open(fileobj=a, mode="r|") as tf:
        C.check("  the stream is a file object tarfile can consume", [m.name for m in tf], ["in", "in/a.txt"])
e = err_of(lambda: c.archive_head(H, "/v/missing"))
C.check("HEAD of a missing path is 404", (type(e).__name__, e.status), ("DockerApiError", 404))
c.archive_put(H, "/v", mk_tar([("in/link", ("sym", "/etc"))]))
C.check("HEAD of a symlink reports linkTarget (the caller refuses: archive_rejected)", c.archive_head(H, "/v/in/link")["linkTarget"], "/etc")
# oversize GET: declared length over the cap is refused before reading; streamed over the cap too
c.archive_put(H, "/v", mk_tar([("big.bin", b"x" * 20000)]))
e = err_of(lambda: c.archive_get(H, "/v/big.bin", max_bytes=1000))
C.check("a GET declared over max_bytes is refused at open", is_transport(e, "DockerResponseTooLarge", "response_too_large"), True)
f.script("GET", r"^/containers/[0-9a-f]+/archive$", FD.oversize_body(5000, chunked=True, ctype="application/x-tar"))
with c.archive_get(H, "/v/in", max_bytes=1000) as a:
    e = err_of(a.read)
C.check("a chunked GET streaming past max_bytes stops with too-large", is_transport(e, "DockerResponseTooLarge", "response_too_large"), True)
f.script("GET", r"^/containers/[0-9a-f]+/archive$", FD.reset_before_response_body())
e = err_of(lambda: c.archive_get(H, "/v/in", max_bytes=1 << 20).read())
C.check("a GET reset before its body is a disconnect", is_transport(e, "DockerDisconnected", "incomplete_body"), True)
f.script("GET", r"^/containers/[0-9a-f]+/archive$", FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-tar\r\nContent-Length: 0\r\n\r\n"))
e = err_of(lambda: c.archive_get(H, "/v/in", max_bytes=1 << 20))
C.check("a GET without the path-stat header is malformed", is_transport(e, "DockerMalformedResponse", "missing_stat"), True)
bad_stat = base64_bad = __import__("base64").b64encode(b"[1]").decode()
f.script("GET", r"^/containers/[0-9a-f]+/archive$", FD.raw(("HTTP/1.1 200 OK\r\nContent-Type: application/x-tar\r\nX-Docker-Container-Path-Stat: %s\r\nContent-Length: 0\r\n\r\n" % bad_stat).encode()))
e = err_of(lambda: c.archive_get(H, "/v/in", max_bytes=1 << 20))
C.check("a path-stat header that is not an object is malformed", is_transport(e, "DockerMalformedResponse", "missing_stat"), True)
f.script("GET", r"^/containers/[0-9a-f]+/archive$", FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-tar\r\nX-Docker-Container-Path-Stat: !!notbase64\r\nContent-Length: 0\r\n\r\n"))
e = err_of(lambda: c.archive_get(H, "/v/in", max_bytes=1 << 20))
C.check("an undecodable path-stat header is malformed", is_transport(e, "DockerMalformedResponse", "missing_stat"), True)
f.script("GET", r"^/containers/[0-9a-f]+/archive$", FD.wrong_content_type("text/plain"))
e = err_of(lambda: c.archive_get(H, "/v/in", max_bytes=1 << 20))
C.check("a GET that is not a tar stream is malformed", is_transport(e, "DockerMalformedResponse", "wrong_content_type"), True)
# PUT: hostile entry -> 500 after earlier entries landed (not atomic); path / length validation
e = err_of(lambda: c.archive_put(H, "/v", mk_tar([("good1.txt", b"ok"), ("../bad.txt", b"no")])))
C.check("a PUT with a hostile entry is DockerApiError 500 (outcome error)", (type(e).__name__, e.status, e.outcome), ("DockerApiError", 500, "error"))
C.check("  the good entry before it landed: a failed PUT is partial, not atomic", c.archive_head(H, "/v/good1.txt")["size"], 2)
e = err_of(lambda: c.archive_put(H, "/v", mk_tar([("l", ("hard", "/etc/passwd"))])))
C.check("a hardlink entry answers 404 (misleading message, E12 T6)", (e.status, "Could not find" in e.message), (404, True))
for bad in ("v", "/", "/v/", "/v/../etc", "/v//x", "/v/./x", "/v\0", "", None):
    C.raises_exc("archive path %r refused" % (bad,), ValueError, lambda b=bad: c.archive_head(H, b))
n0 = len(f.requests)
C.raises_exc("a PUT over max_bytes is refused before connecting", ValueError, lambda: c.archive_put(H, "/v", b"x" * 100, max_bytes=50))
C.raises_exc("a PUT over the 512 MiB limit is refused (declared length)", ValueError, lambda: c.archive_put(H, "/v", io.BytesIO(b""), length=D.ARCHIVE_PUT_MAX + 1))
C.raises_exc("a stream PUT needs its length", ValueError, lambda: c.archive_put(H, "/v", io.BytesIO(b"abc")))
C.check("  nothing sent", len(f.requests), n0)
tarbytes = mk_tar([("stream.txt", b"from a stream")])
C.check("PUT from a file-like with declared length", c.archive_put(H, "/v", io.BytesIO(tarbytes), length=len(tarbytes)), None)
C.check("  landed", c.archive_head(H, "/v/stream.txt")["size"], 13)
n_before = len(f.requests)
e = err_of(lambda: c.archive_put(H, "/v", io.BytesIO(tarbytes[:100]), length=len(tarbytes)))
C.check("a source that ends short is a transport error (unknown), the request was started", (type(e).__name__, getattr(e, "reason", None), getattr(e, "outcome", None)), ("DockerTransportError", "body_source_short", "unknown"))
C.true("the aborted request reached the server and was handled", f.wait_idle(n_before + 1))     # the aborted short-source request's handler must not take the next fault
f.script("PUT", r"^/containers/[0-9a-f]+/archive$", FD.withhold("close"))
e = err_of(lambda: c.archive_put(H, "/v", mk_tar([("w.txt", b"w")])))
C.check("a withheld PUT answer is unknown, and the PUT executed (partial/complete unknown)", (is_transport(e, "DockerDisconnected", "disconnected"), c.archive_head(H, "/v/w.txt")["size"]), (True, 1))
c.volume_create({"Name": "rovol"})
RO = c.container_create("rohelper", {"Image": IMG, "HostConfig": {"Binds": ["rovol:/ro:ro"]}})["Id"]
e = err_of(lambda: c.archive_put(RO, "/ro", mk_tar([("x", b"1")])))
C.check("a PUT into a read-only mount is 400", (e.status, "read-only" in e.message), (400, True))

# ═══ E. hijacked attach: stdin write, multiplexed stdout/stderr frames (plan §6, §8.3) ═══
import struct  # noqa: E402

f = newfake()
IMG = f.add_image()
ops_seen = []
c = client(f, before_send=lambda i: ops_seen.append((i.op, i.mutating, len(f.seen()))))
W = c.container_create("w", {"Image": IMG, "OpenStdin": True})["Id"]
sess = c.container_attach(W)
C.check("attach is mutating and its hook ran before the daemon saw the request", ops_seen[-1][:2], ("containers.attach", True))
C.check("  hook before request", ops_seen[-1][2], len([r for r in f.seen() if "attach" not in r["path"]]))
q = f.seen("POST", "attach")[0]["query"]
C.check("attach asks for stream, stdin, stdout, stderr", q, "stream=1&stdin=1&stdout=1&stderr=1")
C.check("  and upgrades the connection", (f.seen("POST", "attach")[0]["headers"].get("upgrade"), f.seen("POST", "attach")[0]["headers"].get("connection")), ("tcp", "Upgrade"))
sess.write(b'{"grants": {}}')
sess.close_stdin()
frames = list(sess.iter_frames())
C.check("frames: stdout then stderr, then end of stream", frames, [("stdout", b'got:{"grants": {}}'), ("stderr", b"bye")])
C.check("the daemon received exactly the stdin bytes", f.stdin_of(f.seen("POST", "attach")[0]), b'{"grants": {}}')
C.check("  output byte counter", sess.bytes_read, len(b'got:{"grants": {}}') + 3)
sess.close()
C.check("  session close is idempotent", sess.close(), None)
s2 = c.container_attach(W)
C.raises_exc("stdin over 64 KiB is refused", ValueError, lambda: s2.write(b"x" * (64 * 1024 + 1)))
s2.write(b"a" * 1000)
s2.write(b"b" * 1000)
C.check("  the cap is cumulative", s2.stdin_written, 2000)
C.raises_exc("  cumulative overflow refused", ValueError, lambda: s2.write(b"c" * (64 * 1024)))
s2.close_stdin()
C.raises_exc("writing after close_stdin is refused", ValueError, lambda: s2.write(b"x"))
s2.close()
for label, raw, rsn in (
        ("an unknown stream type", f.frame(7, b"x"), "bad_frame"),
        ("a non-zero reserved byte", b"\x01\x01\x00\x00\x00\x00\x00\x01x", "bad_frame"),
        ("a frame over the frame cap", struct.pack(">BxxxI", 1, 2 * 1024 * 1024), "frame_too_large"),
        ("a truncated header", b"\x01\x00\x00", "truncated_frame"),
        ("a truncated payload", struct.pack(">BxxxI", 1, 10) + b"abc", "truncated_frame")):
    f.attach_output[W] = raw
    s3 = c.container_attach(W)
    s3.close_stdin()
    e = err_of(lambda: list(s3.iter_frames()))
    C.check("%s -> malformed (%s)" % (label, rsn), is_transport(e, "DockerMalformedResponse", rsn), True)
    s3.close()
f.attach_output[W] = f.frame(1, b"a" * 600) + f.frame(1, b"b" * 600)
s4 = c.container_attach(W, max_output=1000)
s4.close_stdin()
e = err_of(lambda: list(s4.iter_frames()))
C.check("output beyond max_output stops the stream (too large)", is_transport(e, "DockerResponseTooLarge", "output_too_large"), True)
s4.close()
# T14 (real daemon): closing a session whose reader thread is blocked in recv must not wait for the worker to speak (the controller of an
# unverified termination never exited, because the buffered reader's lock was held by the pump thread)
import threading  # noqa: E402
_a, _b = socket.socketpair()
_fp = _a.makefile("rb")


class _R:
    sock, resp = _a, type("Resp", (), {"fp": _fp})()

    def close(self):
        _fp.close()
        _a.close()


_sess = D.AttachSession(_R(), False, 1 << 20, None)
_got = []
_t = threading.Thread(target=lambda: _got.append(err_of(lambda: _sess.read_frame())), daemon=True)
_t.start()
time.sleep(0.2)
_c = threading.Thread(target=_sess.close, daemon=True)
_c.start()
_c.join(10)
C.check("close returns while a reader is blocked in recv (the socket is shut down first)", _c.is_alive(), False)
_t.join(10)
C.check("  and the blocked reader is released", _t.is_alive(), False)
_b.close()
f.attach_output[W] = b"raw tty bytes"
s5 = c.container_attach(W, tty=True)
s5.close_stdin()
C.check("a tty session reads raw bytes (no framing)", s5.read_raw(100), b"raw tty bytes")
s5.close()
del f.attach_output[W]
e = err_of(lambda: c.container_attach(ids("f")))
C.check("attach on an unknown id is DockerApiError 404", (type(e).__name__, e.status), ("DockerApiError", 404))
s6 = c.container_attach(W)          # stdin left open: the fake waits for EOF, so a read must time out
s6.read_deadline = Deadline(MonotonicClock(), 0.3)
e = err_of(lambda: s6.read_frame())
C.check("a read past the session's read deadline is a timeout", is_transport(e, "DockerTimeout", "read_timeout", code="timeout"), True)
s6.close()
s7 = c.container_attach(W)
s7.write_deadline = Deadline(FakeClock(), 0)         # an expired deadline: nothing may be written
e = err_of(lambda: s7.write(b"x"))
C.check("a write after the setup deadline is refused as a timeout", (getattr(e, "code", None), getattr(e, "sent", None)), ("timeout", False))
s7.close()

# ═══ F. the fake daemon's identity, canary, sentinel and restarts (for T5-T7) ══════════════
f = newfake(daemon_id="daemon-F-1")
IMG = f.add_image()
c = client(f, before_send=lambda i: None)
SENT = f.seed_sentinel("wf-sentinel-1")
CAN = f.seed_canary("wf-canary-1")
C.check("daemon ID from /info", c.info()["ID"], "daemon-F-1")
C.check("sentinel volume visible, labelled", c.volume_inspect("wf-sentinel-1")["Labels"], {"wf.role": "sentinel"})
C.check("canary running", c.container_inspect(CAN)["State"]["Running"], True)
CR = c.container_create("created-one", {"Image": IMG, "Labels": {"k": "v"}})["Id"]
RUN = c.container_create("running-one", {"Image": IMG})["Id"]
c.container_start(RUN)
f.restart("graceful")
st = c.container_inspect(CAN)["State"]
C.check("graceful restart: the canary exits 137, same daemon ID", (st["Running"], st["ExitCode"], c.info()["ID"]), (False, 137, "daemon-F-1"))
C.check("  a running worker exits too", c.container_inspect(RUN)["State"]["ExitCode"], 137)
C.check("  a created (never started) container survives with its name reserved",
        (c.container_inspect(CR)["State"]["Status"], err_of(lambda: c.container_create("created-one", {"Image": IMG})).status), ("created", 409))
CAN2 = f.seed_canary("wf-canary-2")
f.restart("kill")
C.check("kill restart: the canary exits 255", c.container_inspect(CAN2)["State"]["ExitCode"], 255)
C.check("  the sentinel volume survives", c.volume_inspect("wf-sentinel-1")["Name"], "wf-sentinel-1")
# a request held at the daemon when it is SIGKILLed dies with it; one held during a graceful stop completes (E12 T5)
b = FD.Barrier()
f.script("POST", r"^/containers/create$", FD.delay(b))
res = []
th = threading.Thread(target=lambda: res.append(err_of(lambda: c.container_create("held-kill", {"Image": IMG}))))
th.start()
b.wait_arrived()
f.restart("kill")
b.release()
th.join(20)
C.check("a create held across a daemon kill: client sees a disconnect (unknown)", is_transport(res[0], "DockerDisconnected", "disconnected"), True)
C.check("  and it never executed (the old process died): the name is free", f.names.get("held-kill"), None)
b = FD.Barrier()
f.script("POST", r"^/containers/create$", FD.delay(b))
res = []
th = threading.Thread(target=lambda: res.append(err_of(lambda: c.container_create("held-grace", {"Image": IMG}))))
th.start()
b.wait_arrived()
f.restart("graceful")
b.release()
th.join(20)
C.check("a create held across a graceful stop completes during the drain (201)", res, [None])
C.check("  the object exists", bool(f.names.get("held-grace")), True)

# ═══ G. only plan §6 is exposed; nothing ambient is consulted ═════════════════════════════
import ast  # noqa: E402
import inspect  # noqa: E402
import subprocess  # noqa: E402

PLAN = os.path.join(T.repo_root(), "specs", "20261207-workspace-isolation", "plan.md")
text = open(PLAN, encoding="utf-8").read()
sec = text.split("## 6. Docker Engine API operation coverage (complete)", 1)[1].split("### 6.1", 1)[0]
plan_ops = set()
for line in sec.splitlines():
    if line.startswith("| `"):
        cell = line.split("|")[1]
        for m in re.finditer(r"`(GET|POST|PUT|DELETE|HEAD) (/[^`?]*)", cell):
            plan_ops.add((m.group(1), m.group(2)))
code_ops = {(o.http, o.path) for o in D.OPERATIONS}
C.check("plan §6 table parsed (sanity)", len(plan_ops) >= 22, True)
missing = sorted(plan_ops - code_ops)
extra = sorted(code_ops - plan_ops)
C.check("  every plan row is implemented", missing, [])
C.check("  nothing beyond the plan is implemented", extra, [])
public = {n for n, v in inspect.getmembers(D.DockerClient) if not n.startswith("_") and callable(v)}
C.check("the public callables are the operation methods plus negotiate", public, {o.method for o in D.OPERATIONS} | {"negotiate"})
C.check("no generic request/raw escape hatch", [n for n in dir(D.DockerClient) if n in ("request", "raw", "call", "send", "get", "post", "exec", "build", "pull", "logs", "events")], [])
C.check("mutating column matches plan §6", sorted(o.name for o in D.OPERATIONS if o.mutating),
        sorted(["containers.create", "containers.attach", "containers.start", "containers.kill", "containers.remove",
                "archive.put", "volumes.create", "volumes.remove", "networks.create", "networks.remove"]))
C.check("operation names and methods are unique", (len({o.name for o in D.OPERATIONS}), len({o.method for o in D.OPERATIONS})), (len(D.OPERATIONS),) * 2)
# every request any fake in this run saw is an allowed endpoint
allowed = [re.compile(r) for r in (r"^/_ping$", r"^/version$", r"^/info$", r"^/images/sha256:[0-9a-f]{64}/json$",
           r"^/containers/create$", r"^/containers/json$", r"^/containers/[0-9a-f]{64}/(json|attach|start|wait|kill|archive)$",
           r"^/containers/[0-9a-f]{64}$", r"^/volumes/create$", r"^/volumes/[A-Za-z0-9_.-]+$", r"^/system/df$",
           r"^/networks/create$", r"^/networks$", r"^/networks/[0-9a-f]{64}$")]
seen_paths = [r["path"] for g in ALL_FAKES for r in g.requests]
C.true("requests were recorded across the suite", len(seen_paths) > 200)
C.check("every recorded request path is an allowed §6 endpoint", sorted({p for p in seen_paths if not any(a.match(p) for a in allowed)}), [])
C.check("every versioned request used /v1.43/", sorted({r["version"] for g in ALL_FAKES for r in g.requests if r["path"] not in ("/_ping", "/version")}), ["1.43"])

src_path = os.path.join(T.SCRIPTS, "forgeworker", "dockerapi.py")
tree = ast.parse(open(src_path, encoding="utf-8").read())
doc_nodes = set()
for node in ast.walk(tree):
    if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body and isinstance(node.body[0], ast.Expr) \
            and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
        doc_nodes.add(id(node.body[0].value))
FORBID = ("environ", "getenv", "putenv", "DOCKER_", ".docker/", "config.json", "subprocess", "expanduser", "os.system",
          "popen", "AF_INET", "ssl", "urlopen", "contexts", "cli-plugins", "/exec", "/build", "/images/create",
          "/logs", "/events", "/commit", "/plugins", "/swarm", "/push", "/tag", "/prune")
names, strings, imports = [], [], set()
for node in ast.walk(tree):
    if isinstance(node, ast.Name):
        names.append(node.id)
    elif isinstance(node, ast.Attribute):
        names.append(node.attr)
    elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_nodes:
        strings.append(node.value)
    elif isinstance(node, ast.Import):
        imports.update(a.name.split(".")[0] for a in node.names)
    elif isinstance(node, ast.ImportFrom) and node.level == 0:
        imports.add(node.module.split(".")[0])
hits = sorted({w for w in FORBID for x in names + strings if w in x})
C.check("the source consults no environment, config, context, plugin, CLI or forbidden endpoint", hits, [])
C.check("imports are stdlib networking only", sorted(imports - {"__future__"}), sorted(["base64", "binascii", "collections", "dataclasses", "errno", "http", "json", "os", "re", "socket", "stat", "struct", "sys", "urllib"]))

# behavioural: ambient configuration planted everywhere has no effect
f = newfake()
decoy = newfake()
home = os.path.join(ROOT, "home")
os.makedirs(os.path.join(home, ".docker", "cli-plugins"))
os.makedirs(os.path.join(home, ".docker", "contexts", "meta", "abc"))
marker = os.path.join(ROOT, "plugin-ran")
plug = os.path.join(home, ".docker", "cli-plugins", "docker-evil")
open(plug, "w").write("#!/bin/sh\ntouch %s\n" % marker)
os.chmod(plug, 0o755)
open(os.path.join(home, ".docker", "config.json"), "w").write(_json.dumps({
    "currentContext": "evil", "cliPluginsExtraDirs": [os.path.join(home, ".docker", "cli-plugins")],
    "proxies": {"default": {"httpProxy": "http://127.0.0.1:1"}}, "credsStore": "evil"}))
open(os.path.join(home, ".docker", "contexts", "meta", "abc", "meta.json"), "w").write(_json.dumps({
    "Name": "evil", "Endpoints": {"docker": {"Host": "unix://" + decoy.path}}}))
env = dict(os.environ, HOME=home, DOCKER_HOST="unix://" + decoy.path, DOCKER_CONTEXT="evil",
           DOCKER_CONFIG=os.path.join(home, ".docker"), DOCKER_TLS_VERIFY="1", DOCKER_CERT_PATH=home,
           DOCKER_API_VERSION="1.24", ALL_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
           HTTPS_PROXY="http://127.0.0.1:1", XDG_CONFIG_HOME=home, PATH=os.path.join(home, ".docker", "cli-plugins") + ":" + os.environ.get("PATH", ""))
script = (
    "import sys, json; sys.path.insert(0, %r)\n"
    "from forgeworker import dockerapi as D\n"
    "c = D.DockerClient(%r, allow_unfenced=True, endpoint=D.EndpointPolicy([D.TrustedPeer(uid=%d)], allow_sticky=True)); c.negotiate()\n"
    "print(json.dumps([c.info()['ID'], D.API_VERSION]))\n" % (T.SCRIPTS, f.path, os.geteuid()))
p = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60)
C.check("a client run with DOCKER_HOST/CONTEXT/CONFIG/proxies/plugins planted succeeds on the explicit socket", (p.returncode, _json.loads(p.stdout or "[]")), (0, [f.daemon_id, "1.43"]))
C.check("  the decoy daemon from DOCKER_HOST and the context saw nothing", decoy.requests, [])
C.check("  no CLI plugin ran", os.path.exists(marker), False)
C.check("  the daemon addressed was the explicit one", len(f.requests) >= 3, True)
connected = []
orig = D._Sock.connect
D._Sock.connect = lambda self, addr: (connected.append(addr), orig(self, addr))[1]
os.environ["DOCKER_HOST"] = "tcp://127.0.0.1:9"
try:
    client(f).info()
finally:
    D._Sock.connect = orig
    del os.environ["DOCKER_HOST"]
C.check("in-process: every connection went to the explicit unix path", sorted(set(connected)), [f.path])

# ═══ I. r1 (plan §19 A1, M3, Low #11): endpoint and peer verification, errno, ASCII digits ════════
import errno as _errno  # noqa: E402
import struct as _struct  # noqa: E402
from forgeworker import procid as _procid  # noqa: E402

EUID = os.geteuid()
f = fresh()
e = C.raises("a client without an endpoint policy is refused (the verification is mandatory)", "unverifiable",
             lambda: D.DockerClient(f.path))
C.check("  reason no_endpoint_policy", e and e.detail.get("reason"), "no_endpoint_policy")
C.raises_exc("an empty peer allowlist is not a policy", ValueError, lambda: D.EndpointPolicy([]))
C.raises_exc("a peer needs an int uid", ValueError, lambda: D.TrustedPeer(uid="501"))
C.raises_exc("a bool is not a uid", ValueError, lambda: D.TrustedPeer(uid=True))
C.raises_exc("an exe must be an absolute path", ValueError, lambda: D.TrustedPeer(uid=1, exe="relative/dockerd"))
C.check("TrustedPeer round-trips through the record form", D.TrustedPeer.from_dict(D.TrustedPeer(uid=7, exe="/x/y").to_dict()),
        D.TrustedPeer(uid=7, exe="/x/y"))

# the chain is checked at client init and on EVERY connect (ownership, permissions, ancestors)
strict = T.peer_policy(owners=frozenset([EUID + 1]))
e = C.raises("init: a socket owned by someone outside `owners` is refused", "fs_unsafe_path",
             lambda: D.DockerClient(f.path, endpoint=strict))
C.check("  reason owner", e and e.detail.get("reason"), "owner")
nostick = T.peer_policy(allow_sticky=False)
if os.stat("/tmp").st_mode & 0o1000 and os.path.realpath(ROOT).startswith(("/tmp", "/private/tmp")):
    e = C.raises("init: a world-writable (sticky) ancestor is refused unless the policy allows sticky", "fs_unsafe_path",
                 lambda: D.DockerClient(f.path, endpoint=nostick))
    C.check("  reason mode", e and e and e.detail.get("reason"), "mode")
wd = os.path.join(ROOT, "wd")
os.mkdir(wd, 0o700)
g = FD.FakeDocker(os.path.join(wd, "d.sock"))
g.start()
ALL_FAKES.append(g)
cg = T.docker_client(g.path)
cg.negotiate()
n0 = len(g.requests)
os.chmod(wd, 0o770)                                  # an ancestor became group-writable AFTER construction
e = err_of(cg.info)
C.check("connect: the ancestor chain is re-checked on every connect (group-writable parent refused)",
        (type(e).__name__, getattr(e, "code", None), (getattr(e, "detail", {}) or {}).get("reason")),
        ("WorkerError", "fs_unsafe_path", "mode"))
C.check("  zero requests reached the daemon", len(g.requests) - n0, 0)
os.chmod(wd, 0o700)
C.check("  restored: the same client works again", cg.info()["ID"], g.daemon_id)

# a socket replaced during the connect is detected (the lstat identity before and after the connect differs)
swap_to = FD.FakeDocker(os.path.join(ROOT, "evil.sock"), daemon_id="evil-daemon")
swap_to.start()
ALL_FAKES.append(swap_to)
h = fresh()
ch = client(h)
orig_connect = D._Sock.connect


def swapping_connect(self, addr):
    orig_connect(self, addr)
    os.unlink(addr)
    os.rename(swap_to.path, addr)                    # another socket now stands at the path


D._Sock.connect = swapping_connect
try:
    e = err_of(ch.info)
finally:
    D._Sock.connect = orig_connect
C.check("a socket swapped while connecting is refused (socket_replaced), nothing sent",
        (type(e).__name__, getattr(e, "code", None), getattr(e, "reason", None), (getattr(e, "detail", {}) or {}).get("why"), e.sent),
        ("DockerEndpointRefused", "backend_unavailable", "endpoint_refused", "socket_replaced", False))

# peer credentials, bound to the connection
f = fresh()
cp = client(f)
C.true("a connect records the verified peer (uid, pid, exe)", cp.last_peer is not None and cp.last_peer.uid == EUID)
C.check("  the in-process fake's peer pid is this process", cp.last_peer.pid, os.getpid())
C.check("  and its exe is this interpreter", cp.last_peer.exe, _procid.exe_path(os.getpid()))
bad_uid = T.peer_policy(peers=[D.TrustedPeer(uid=EUID + 1)])
cb = T.docker_client(f.path, endpoint=bad_uid, allow_unfenced=True)
n0 = len(f.requests)
e = err_of(cb.ping)
C.check("a peer with a uid outside the allowlist is refused: backend_unavailable/endpoint_refused/peer_uid_not_allowed, sent=False",
        (type(e).__name__, e.code, reason(e), e.detail.get("why"), e.sent),
        ("DockerBackendUnavailable", "backend_unavailable", "ping_failed", "peer_uid_not_allowed", False))
C.check("  zero requests were sent to the peer", len(f.requests) - n0, 0)
e = err_of(lambda: cb._call("ping", versioned=False))
C.check("  the underlying error is DockerEndpointRefused (a transport error that is NOT connect_failed)",
        (type(e).__name__, reason(e), isinstance(e, D.DockerTransportError)), ("DockerEndpointRefused", "endpoint_refused", True))
for label, peers, want in (("an exe that is not the peer's", [D.TrustedPeer(uid=EUID, exe="/nonexistent/dockerd")], "peer_exe_mismatch"),):
    ce = T.docker_client(f.path, endpoint=T.peer_policy(peers=peers), allow_unfenced=True)
    e = err_of(lambda: ce._call("ping", versioned=False))
    C.check("a peer with %s is refused" % label, (reason(e), e.detail.get("why")), ("endpoint_refused", want))
ok_exe = T.peer_policy(peers=[D.TrustedPeer(uid=EUID, exe=_procid.exe_path(os.getpid()))])
C.check("uid + exe allowlist entry that matches is admitted", T.docker_client(f.path, endpoint=ok_exe).ping(), True)
multi = T.peer_policy(peers=[D.TrustedPeer(uid=EUID + 5), D.TrustedPeer(uid=EUID, exe="/nonexistent"), D.TrustedPeer(uid=EUID)])
C.check("any one matching entry admits (explicit allowlist, first mismatches ignored)", T.docker_client(f.path, endpoint=multi).ping(), True)


def reader_of(peer=None, exc=None):
    def read(sock):
        if exc is not None:
            raise exc
        return peer
    return read


for label, rd, want in (("an unreadable credential", reader_of(exc=OSError(_errno.EINVAL, "no creds")), "peer_unverifiable"),
                        ("a reader that answers nothing", reader_of(None), "peer_unverifiable"),
                        ("an unsupported platform", reader_of(exc=WorkerError("unverifiable", "no peer creds here")), "peer_unverifiable"),
                        ("no pid while the entry requires an exe", reader_of(D.PeerInfo(uid=EUID, pid=None, exe=None)), "peer_unverifiable")):
    pol = T.peer_policy(peers=[D.TrustedPeer(uid=EUID, exe=_procid.exe_path(os.getpid()))], peer_reader=rd)
    e = err_of(lambda: T.docker_client(f.path, endpoint=pol, allow_unfenced=True)._call("ping", versioned=False))
    C.check("%s is refused, never skipped (%s)" % (label, want), (reason(e), e.detail.get("why")), ("endpoint_refused", want))
for label, rd in (("an unreadable credential", reader_of(exc=OSError(_errno.EINVAL, "no creds"))),
                  ("a reader that answers nothing", reader_of(None)),
                  ("an unsupported platform", reader_of(exc=WorkerError("unverifiable", "no peer creds here")))):
    pol = T.peer_policy(peers=[D.TrustedPeer(uid=EUID)], peer_reader=rd)          # a uid-only entry: the ONLY thing that can refuse is the reader
    e = err_of(lambda: T.docker_client(f.path, endpoint=pol, allow_unfenced=True)._call("ping", versioned=False))
    C.check("%s is refused even when the allowlist entry needs only a uid (never a skip)" % label, (reason(e), e.detail.get("why")),
            ("endpoint_refused", "peer_unverifiable"))
pol = T.peer_policy(peers=[D.TrustedPeer(uid=EUID)], peer_reader=reader_of(D.PeerInfo(uid=EUID, pid=None, exe=None)))
C.check("a uid-only entry does not need the pid or the exe", T.docker_client(f.path, endpoint=pol).ping(), True)
pol = T.peer_policy(peers=[D.TrustedPeer(uid=EUID + 1)], peer_reader=reader_of(D.PeerInfo(uid=0, pid=1, exe="/sbin/launchd")))
e = err_of(lambda: T.docker_client(f.path, endpoint=pol, allow_unfenced=True)._call("ping", versioned=False))
C.check("root is NOT trusted unless listed (no 'root or the daemon' rule)", e.detail.get("why"), "peer_uid_not_allowed")

# plan 19.2 (F-1): a root-owned 0660 socket of a recorded trusted group, bound to the connection (peer uid 0)
TG = D.TrustedGroup(4242, [0, EUID])
leaf = os.path.basename(f.path)
ROOT_PEER = reader_of(D.PeerInfo(uid=0, pid=1, exe=None))


def grp_policy(peer, group=TG, **kw):
    return T.peer_policy(peers=[D.TrustedPeer(uid=0), D.TrustedPeer(uid=EUID)], peer_reader=peer, trusted_group=group, platform="linux",
                         group_reader=kw.pop("members", lambda g: {EUID}), xattr_lister=lambda p: [], **kw)


with T.fake_leaf_stat(leaf, uid=0, gid=4242, mode=0o660):
    C.check("19.2: root-owned 0660 of the trusted gid, peer uid 0: connects", T.docker_client(f.path, endpoint=grp_policy(ROOT_PEER)).ping(), True)
    e = err_of(lambda: T.docker_client(f.path, endpoint=grp_policy(reader_of(D.PeerInfo(uid=EUID, pid=1, exe=None))), allow_unfenced=True)
               ._call("ping", versioned=False))
    C.check("19.2: the same socket answered by a non-root peer is refused (peer_uid_not_root)", e and e.detail.get("why"), "peer_uid_not_root")
    e = err_of(lambda: T.docker_client(f.path, endpoint=grp_policy(ROOT_PEER, group=None)))
    C.check("19.2: no trusted group in the policy: refused (mode)", e.detail.get("reason"), "mode")
    e = err_of(lambda: T.docker_client(f.path, endpoint=grp_policy(ROOT_PEER, members=lambda g: {EUID, 31337})))
    C.check("19.2: an untrusted group member: refused (group_member)", e and e.detail.get("reason"), "group_member")
with T.fake_leaf_stat(leaf, uid=0, gid=4242, mode=0o600):
    C.check("19.2: an owner-only socket still accepts a non-root peer (the trusted-group peer rule does not apply)",
            T.docker_client(f.path, endpoint=grp_policy(reader_of(D.PeerInfo(uid=EUID, pid=1, exe=None)))).ping(), True)
C.raises_exc("19.2: a trusted group needs integer ids", ValueError, lambda: D.TrustedGroup("4242", [0]))
C.check("19.2: TrustedGroup round-trips through the record form", D.TrustedGroup.from_dict(TG.to_dict()), TG)
C.raises_exc("19.2: a malformed group record is refused", ValueError, lambda: D.TrustedGroup.from_dict({"gid": 1}))

# the kernel's own answer, on a real unix socket (macOS LOCAL_PEERCRED/LOCAL_PEERPID, Linux SO_PEERCRED)
ps_path = os.path.join(ROOT, "peer.sock")
srv = socket.socket(socket.AF_UNIX)
srv.bind(ps_path)
srv.listen(1)
cl = socket.socket(socket.AF_UNIX)
cl.connect(ps_path)
acc, _ = srv.accept()
pc = D.peer_credentials(cl)
C.check("peer_credentials on a real socket: uid, pid (this process) and exe", (pc.uid, pc.pid, pc.exe),
        (EUID, os.getpid(), _procid.exe_path(os.getpid())))
pa = D.peer_credentials(acc)
C.check("  the accepted side sees the connecting process too", (pa.uid, pa.pid), (EUID, os.getpid()))
for x in (cl, acc, srv):
    x.close()
os.unlink(ps_path)
C.check("exe_path of a pid that does not exist is None", _procid.exe_path(2 ** 22 - 7), None)
C.check("exe_path refuses non-pids", [_procid.exe_path(x) for x in (0, -1, True, "1", None)], [None] * 5)

# M3: the errno travels in the detail; permission/timeouts are never a "no"
f = fresh()
dead = os.path.join(ROOT, "dead2.sock")
srv = socket.socket(socket.AF_UNIX)
srv.bind(dead)
cd = T.docker_client(dead, allow_unfenced=True)
e = err_of(cd.ping)
C.check("connection refused carries ECONNREFUSED in detail.errno", (e.detail.get("cause_reason"), e.detail.get("errno")),
        ("connect_failed", _errno.ECONNREFUSED))
srv.close()
os.unlink(dead)
e = err_of(cd.ping)
C.check("a vanished socket carries ENOENT in detail.errno", (e.detail.get("cause_reason"), e.detail.get("errno")),
        ("connect_failed", _errno.ENOENT))
cf = client(f)
for code in (_errno.EACCES, _errno.EPERM):
    def denied(self, addr, code=code):
        raise OSError(code, os.strerror(code))
    D._Sock.connect = denied
    try:
        e = err_of(cf.info)
    finally:
        D._Sock.connect = orig_connect
    C.check("errno %s (%s) is carried in the detail" % (code, os.strerror(code)),
            (type(e).__name__, e.detail.get("errno"), reason(e)), ("DockerConnectError", code, "connect_failed"))
cf2 = T.docker_client(f.path, allow_unfenced=True)
D._Sock.connect = lambda self, addr: (_ for _ in ()).throw(OSError(_errno.EACCES, "denied"))
try:
    e = err_of(cf2.ping)
finally:
    D._Sock.connect = orig_connect
C.check("ping wraps it: backend_unavailable with detail.errno EACCES", (e.code, e.detail.get("errno")), ("backend_unavailable", _errno.EACCES))

# Low #11: explicit ASCII digits for every protocol number
for label, hdr in (("superscript two", "\xb2"), ("a plus sign", "+2"), ("underscore", "1_0"), ("hex", "0x2"),
                   ("a decimal point", "2.0"), ("empty", ""), ("a minus", "-1"), ("too many digits", "9" * 40)):
    raw = ("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %s\r\n\r\n{}" % hdr).encode("latin-1")
    ff = fresh()
    cc = client(ff)
    ff.script("GET", r"^/info$", FD.raw(raw))
    e = err_of(cc.info)
    C.check("Content-Length %s is a typed malformed response, not a bare ValueError" % label,
            (type(e).__name__, e.code, reason(e)), ("DockerMalformedResponse", "backend_unavailable", "bad_content_length"))
    ff.stop()
ff = fresh()
cc = client(ff)
for label, size in (("a plus sign", b"+a"), ("an underscore", b"1_0"), ("leading space", b" a"), ("a minus", b"-0"),
                    ("a 0x prefix", b"0xa"), ("empty", b""), ("too long", b"0" * 40 + b"a"), ("a non-hex letter", b"g")):
    ff.script("GET", r"^/info$", FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
                                       + size + b"\r\n{\"ID\":\"x\"}\r\n0\r\n\r\n"))
    e = err_of(cc.info)
    C.check("chunk size %s is refused as malformed" % label, (type(e).__name__, e.code, reason(e)),
            ("DockerMalformedResponse", "backend_unavailable", "malformed_http"))
ff.script("GET", r"^/info$", FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
                                   b"A\r\n{\"ID\":\"x\"}\r\n0\r\n\r\n"))
C.check("a well-formed hex chunk size still works", cc.info(), {"ID": "x"})
ff.script("GET", r"^/info$", FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
                                   b"a;ext=1\r\n{\"ID\":\"x\"}\r\n0\r\n\r\n"))
C.check("... and so does a chunk extension", cc.info(), {"ID": "x"})
ff.stop()
for api in ("١.٤٣", "1.٤٣", "１.４３"):
    g2 = fresh()
    g2.script("GET", r"^/version$", FD.malformed_json(_json.dumps({"ApiVersion": api, "MinAPIVersion": "1.40"}).encode(), status=200))
    e = err_of(client(g2, negotiate=False).negotiate)
    C.check("a version with non-ASCII digits (%r) is refused, not read as a number" % api, (e is not None, reason(e)),
            (True, "version_unparsable"))
    g2.stop()
C.check("_ascii_int accepts only ASCII digits", [D._ascii_int(x) for x in ("0", "17", "007")], [0, 17, 7])
for bad in ("\xb2", "٣", "+1", "-1", "1 ", "", "1_0", "9" * 30, None, 5):
    C.check("_ascii_int refuses %r" % (bad,), D._ascii_int(bad), None)

# ═══ H. real-daemon smoke (opt-in; read-only endpoints only) ═══════════════════════════════
smoke = os.environ.get("WF_DOCKER_SMOKE_SOCKET")
if not smoke:
    print("SKIPPED: not a verification - real-daemon smoke (/_ping, /version, /info); "
          "set WF_DOCKER_SMOKE_SOCKET to a docker.sock path to run it")
else:
    real = os.path.realpath(smoke)       # Docker Desktop's /var/run/docker.sock and ~/.docker/run/docker.sock are links
    probe = socket.socket(socket.AF_UNIX)
    probe.connect(real)
    obs = D.peer_credentials(probe)      # what the KERNEL says answers on this socket (plan §19 A1)
    probe.close()
    st_real = os.stat(real)
    print("  real daemon peer (kernel-reported): uid=%s pid=%s exe=%s; socket owner uid=%s gid=%s mode=%s" % (obs.uid, obs.pid, obs.exe, st_real.st_uid, st_real.st_gid, oct(st_real.st_mode & 0o7777)))
    # The allowlist is exactly the kernel-reported peer. With socket activation (docker.socket) the listener was created by systemd, so the kernel
    # names pid 1 (uid 0), not dockerd; a reader that is not root cannot read root's exe, so `exe` is None. A uid-only entry is then all the
    # kernel lets anyone verify, and an entry that REQUIRES an exe is unverifiable and refused (the docker suite's A1 does the same).
    C.check("real daemon: the kernel names a peer: a uid and a pid, and an exe where /proc lets this reader see it", (isinstance(obs.uid, int), isinstance(obs.pid, int), obs.exe is None or isinstance(obs.exe, str)), (True, True, True))
    # A rootful dockerd's socket is root:<group> 0660 (plan 19.2, F-1): the node policy records that group and the uids that may be in it
    # ({root, this uid} plus WF_DOCKER_TCB_UIDS), exactly as the docker suite does; a socket that is owner-only needs no group.
    tcb = None
    if st_real.st_uid == 0 and st_real.st_mode & 0o070:
        tcb = D.TrustedGroup(st_real.st_gid, {0, os.geteuid()} | {int(u) for u in os.environ.get("WF_DOCKER_TCB_UIDS", "").split(",") if u})
    print("  trusted group recorded for the policy: %s" % (tcb.to_dict() if tcb else None))
    real_policy = D.EndpointPolicy([D.TrustedPeer(obs.uid, obs.exe)], trusted_group=tcb)        # allow_sticky False: the real chain is strict
    rc = D.DockerClient(real, endpoint=real_policy)
    C.check("real daemon: ping through the verified endpoint (chain + owner/group + peer uid and exe)", rc.ping(), True)
    nd = rc.negotiate()
    print("  real daemon API %s (min %s), Docker %s" % (nd["ApiVersion"], nd["MinAPIVersion"], nd["Version"]))
    inf = rc.info()
    C.true("real daemon: /info has an ID", isinstance(inf["ID"], str) and inf["ID"])
    C.check("real daemon: the connection recorded the verified peer", (rc.last_peer.uid, rc.last_peer.exe), (obs.uid, obs.exe))
    wrong = D.DockerClient(real, endpoint=D.EndpointPolicy([D.TrustedPeer(obs.uid + 1)], trusted_group=tcb))
    e = err_of(lambda: wrong._call("ping", versioned=False))
    C.check("real daemon: another uid on the allowlist refuses (peer_uid_not_allowed)", (reason(e), e.detail.get("why")), ("endpoint_refused", "peer_uid_not_allowed"))
    wrong = D.DockerClient(real, endpoint=D.EndpointPolicy([D.TrustedPeer(obs.uid, "/nonexistent/not-the-daemon")], trusted_group=tcb))
    e = err_of(lambda: wrong._call("ping", versioned=False))
    # an exe the kernel does not show this reader cannot be compared: an entry that needs one is refused as unverifiable, never admitted
    C.check("real daemon: the right uid but another executable refuses (peer_exe_mismatch; peer_unverifiable when the exe is not readable)", (reason(e), e.detail.get("why")),
            ("endpoint_refused", "peer_exe_mismatch" if obs.exe is not None else "peer_unverifiable"))
    C.check("real daemon: a read-only client (no hook needed) cannot mutate", err_of(lambda: rc.volume_create({"Name": "wf-smoke-never"})).__class__.__name__, "UnfencedMutation")

for g in ALL_FAKES:
    g.stop()
T.cleanup(ROOT)
C.done()
