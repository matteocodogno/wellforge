"""A fake Docker Engine API server for the forgeworker suites (WF-008 T4; plan §6, FE E12).

A stdlib unix-socket HTTP server with in-memory containers, volumes, networks and images, built
so T5-T7 can drive deterministic adversarial scenarios. It models the daemon behaviours the
plan relies on (all observed on the real daemons, FE E12):

* container and network names are unique (409), a volume create is idempotent (the first labels
  and CreatedAt stay), everything addressed by an id that was removed answers 404 (also the
  archive endpoints), a container create needs the image to be present (else 404);
* `/_ping`, `/version` (ApiVersion/MinAPIVersion, settable), `/info` (daemon ID), the version
  prefix check (`/v1.30/` is refused), `system/df`, archive HEAD/GET/PUT on a container's bind
  mounts with tar entry handling that is **not atomic** (an invalid entry name answers 500 after
  earlier entries landed), hijacked attach with multiplexed framing;
* a daemon "restart" (same daemon ID, new process): running containers (the epoch canary among
  them) exit 137 after a graceful stop and 255 after a kill; created containers, volumes and
  networks survive.

Faults are scripted per request with `script(method, regex, fault)` and are deterministic: a
request is held at a `Barrier` (events, no sleeps). The path matched is the request path with the
`/vX.Y` prefix and the query removed. Every request is recorded in `requests`, including whether
it was executed (state changed) and whether a response was written.

Fault constructors: `delay`, `withhold`, `reset_mid_response`, `reset_before_request_body`,
`reset_before_response_body`, `slow_body`, `malformed_json`, `oversize_body`, `status`,
`wrong_content_type`, `raw`.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import socket
import struct
import tarfile
import threading
import time
import urllib.parse

REASONS = {101: "UPGRADED", 200: "OK", 201: "Created", 204: "No Content", 304: "Not Modified",
           400: "Bad Request", 404: "Not Found", 409: "Conflict", 500: "Internal Server Error"}


class Barrier:
    """`arrived` is set when the request reaches the held point; the request continues when the
    test calls `release()`. Tests wait on `arrived` with a safety timeout, never sleep."""

    def __init__(self):
        self.arrived = threading.Event()
        self.go = threading.Event()

    def wait_arrived(self, timeout=10):
        return self.arrived.wait(timeout)

    def release(self):
        self.go.set()


class Fault:
    def __init__(self, kind, **kw):
        self.kind = kind
        self.__dict__.update(kw)


def delay(barrier):
    """Hold the request before it is executed (the controller is stuck, a verifier acts)."""
    return Fault("delay", barrier=barrier)


def withhold(mode="close", barrier=None):
    """Execute the request, then write no response: `close` (EOF), `reset` (abortive close) or
    `hold` (keep the connection open until the barrier is released)."""
    return Fault("withhold", mode=mode, barrier=barrier)


def reset_mid_response():
    return Fault("reset_mid_response")


def reset_before_request_body():
    """Read the request headers, then reset without reading the body; nothing is executed."""
    return Fault("reset_before_request_body")


def reset_before_response_body():
    """Execute, write the status line and headers (Content-Length N), reset before any body."""
    return Fault("reset_before_response_body")


def slow_body(barrier):
    """Execute, write the headers, then the body one byte per `barrier` release."""
    return Fault("slow_body", barrier=barrier)


def malformed_json(body=b'{"Id": "', status=None):
    return Fault("malformed_json", body=body, status=status)


def oversize_body(n, chunked=False, ctype=None):
    """A body of ~n bytes (valid JSON unless `ctype` says otherwise), with a Content-Length or chunked."""
    return Fault("oversize_body", n=n, chunked=chunked, ctype=ctype)


def status(code, body=None, execute=False):
    """Answer with `code` (and a JSON `{"message": ...}` body) instead of the real result;
    `execute=True` runs the real handler first (an error after the effect)."""
    return Fault("status", code=code, body=body, execute=execute)


def raw(data):
    """Execute, then write exactly these bytes as the response and close."""
    return Fault("raw", data=data)


def wrong_content_type(ctype="text/html"):
    return Fault("wrong_content_type", ctype=ctype)


class Hijack:
    def __init__(self, cid, stdin):
        self.cid = cid
        self.stdin = stdin


class FakeDocker:
    def __init__(self, path, daemon_id="fake-daemon-0001", api_version="1.57", min_api="1.40"):
        self.path = path
        self.daemon_id = daemon_id
        self.api_version = api_version
        self.min_api = min_api
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.requests = []
        self.containers = {}   # id -> dict
        self.names = {}        # container name -> id
        self.volumes = {}      # name -> dict
        self.networks = {}     # id -> dict
        self.net_names = {}
        self.images = {}
        self.escaped_writes = []   # archive PUTs that went through a symlink `path`
        self.generation = 1        # daemon process generation
        self.restart_kinds = {}    # generation left -> "graceful" | "kill"
        self._ctr = 0
        self._faults = []          # [method, regex, fault, times_left, skip_left]
        self._counts = {}
        self._conns = set()
        self._active = 0
        self._idle = threading.Condition()
        self._stopped = False
        self._barriers = []
        self._srv = None
        self._thread = None
        self.allow_duplicate_networks = False   # models a pre-25 daemon honouring CheckDuplicate=false
        self.attach_output = {}    # container id -> raw bytes to send after stdin EOF (default: echo)

    # ── lifecycle ─────────────────────────────────────────────────────────────────────
    def start(self):
        if os.path.exists(self.path):
            os.unlink(self.path)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path)
        s.listen(64)
        self._srv = s
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stopped = True
        for b in list(self._barriers):
            b.go.set()
        with self.cond:
            self.cond.notify_all()
        try:
            self._srv.close()
        except OSError:
            pass
        for c in list(self._conns):
            try:
                c.close()
            except OSError:
                pass
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.stop()

    # ── scripting ─────────────────────────────────────────────────────────────────────
    def script(self, method, regex, fault, times=1, skip=0):
        """The next `times` matching requests (after `skip` matching ones) get `fault`."""
        for b in (getattr(fault, "barrier", None),):
            if b is not None:
                self._barriers.append(b)
        with self.lock:
            self._faults.append([method, re.compile(regex), fault, times, skip])

    def set_versions(self, api, min_api):
        self.api_version, self.min_api = api, min_api

    def seen(self, method=None, regex=None):
        rx = re.compile(regex) if regex else None
        with self.lock:
            return [r for r in self.requests if (method is None or r["method"] == method)
                    and (rx is None or rx.search(r["path"]))]

    def stdin_of(self, entry, timeout=5.0):
        """The bytes the daemon read from a hijacked attach, once the client has shut its write side. The server thread records
        them only after it sees EOF, which can land a moment AFTER the client's next request (the start) has returned: a test
        that indexes `entry["stdin_received"]` straight away races that thread. Raises if no EOF arrives within `timeout`."""
        end = time.monotonic() + timeout
        while "stdin_received" not in entry:
            if time.monotonic() >= end:
                raise TimeoutError("the attach stdin was not closed within %.1f s" % timeout)
            time.sleep(0.001)
        return entry["stdin_received"]

    def executed(self, method=None, regex=None):
        return [r for r in self.seen(method, regex) if r["executed"]]

    # ── seeding (direct state, no request) ────────────────────────────────────────────
    def new_id(self, kind="c"):
        with self.lock:
            self._ctr += 1
            return hashlib.sha256(("%s:%s:%d" % (self.daemon_id, kind, self._ctr)).encode()).hexdigest()

    def add_image(self, image_id=None, **cfg):
        image_id = image_id or "sha256:" + hashlib.sha256(b"image%d" % len(self.images)).hexdigest()
        self.images[image_id] = {"Id": image_id, "RepoDigests": [], "Architecture": "arm64", "Os": "linux",
                                 "Config": {"User": "10001", "Env": ["PATH=/usr/bin"], "Volumes": None,
                                            "Labels": {}}}
        self.images[image_id].update(cfg)
        return image_id

    def seed_sentinel(self, name="wf-sentinel", labels=None):
        return self._volume_create({"Name": name, "Labels": labels or {"wf.role": "sentinel"}})[2]

    def seed_canary(self, name="wf-canary", image=None, labels=None):
        if image is None:
            image = next(iter(self.images)) if self.images else self.add_image()
        body = {"Image": image, "Cmd": ["sleep", "1000000"], "Labels": labels or {"wf.role": "canary"}}
        st, _, out = self._container_create(name, body)
        cid = json.loads(out)["Id"]
        self._container_start(cid)
        return cid

    def restart(self, kind="graceful"):
        """A new daemon process with the same ID: running containers exit (137 after a graceful
        stop, 255 after SIGKILL/VM stop); `kill` also drops every open connection."""
        code = {"graceful": 137, "kill": 255}[kind]
        with self.cond:
            self.restart_kinds[self.generation] = kind
            self.generation += 1
            for c in self.containers.values():
                if c["State"]["Running"]:
                    self._exit(c, code)
            self.cond.notify_all()
        if kind == "kill":
            for conn in list(self._conns):
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def _exit(self, c, code):
        c["State"].update({"Running": False, "Status": "exited", "ExitCode": code,
                           "FinishedAt": "2026-12-07T10:00:%02dZ" % (self.generation % 60)})

    # ── accept loop ───────────────────────────────────────────────────────────────────
    def _accept(self):
        while not self._stopped:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            self._conns.add(conn)
            with self._idle:
                self._active += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _abort(conn):
        try:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        except OSError:
            pass
        try:
            conn.close()
        except OSError:
            pass

    def _read_request(self, conn):
        buf = b""
        while b"\r\n\r\n" not in buf:
            d = conn.recv(4096)
            if not d:
                return None
            buf += d
        head, rest = buf.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ", 2)
        headers = {}
        for ln in lines[1:]:
            k, _, v = ln.partition(":")
            headers[k.strip().lower()] = v.strip()
        return method, target, headers, rest

    def _read_body(self, conn, headers, rest):
        n = int(headers.get("content-length", "0") or 0)
        body = rest
        while len(body) < n:
            d = conn.recv(min(1 << 20, n - len(body)))
            if not d:
                break
            body += d
        return body[:n], body[n:]

    def _match_fault(self, method, path):
        with self.lock:
            for f in self._faults:
                if f[0] == method and f[1].search(path) and f[3] > 0:
                    key = id(f)
                    if f[4] > 0:
                        f[4] -= 1
                        continue
                    f[3] -= 1
                    return f[2]
        return None

    def wait_idle(self, requests, timeout=10):
        """Block until at least `requests` requests have been logged and every accepted
        connection has been fully handled. A connection that a client opened and aborted may
        still sit unaccepted in the listen backlog, so the caller names how many requests the
        server must have seen (`len(fake.requests)` before the aborted call, plus one). Call it
        before scripting the next fault, so the aborted request's handler cannot consume it.
        Do not call it while a barrier holds a request."""
        with self._idle:
            return self._idle.wait_for(lambda: len(self.requests) >= requests and self._active == 0, timeout)

    def _serve(self, conn):
        entry = None
        try:
            req = self._read_request(conn)
            if req is None:
                return
            method, target, headers, rest = req
            u = urllib.parse.urlsplit(target)
            raw_path = urllib.parse.unquote(u.path)
            m = re.match(r"^/v(\d+\.\d+)(/.*)$", raw_path)
            version, path = (m.group(1), m.group(2)) if m else (None, raw_path)
            query = urllib.parse.parse_qs(u.query, keep_blank_values=True)
            with self.lock:
                entry = {"method": method, "path": path, "raw_path": raw_path, "query": u.query,
                         "version": version, "headers": headers, "executed": False, "responded": False,
                         "body_len": None, "n": len(self.requests), "generation": self.generation,
                         }
                self.requests.append(entry)
            with self._idle:
                self._idle.notify_all()
            fault = self._match_fault(method, path)
            if fault and fault.kind == "reset_before_request_body":
                self._abort(conn)
                return
            body, _ = self._read_body(conn, headers, rest)
            entry["body_len"] = len(body)
            if fault and fault.kind == "delay":
                fault.barrier.arrived.set()
                fault.barrier.go.wait(60)
                fault = None
                # a request held inside a daemon process that was SIGKILLed died with it (E12 T5);
                # a graceful stop lets it finish during the drain
                if self.restart_kinds.get(entry["generation"]) == "kill":
                    self._abort(conn)
                    conn = None
                    return
            if fault and fault.kind == "status" and not fault.execute:
                self._send(conn, entry, fault.code, "application/json", self._msg(fault))
                return
            res = self._route(method, path, version, query, headers, body, entry)
            if fault and fault.kind == "status":
                self._send(conn, entry, fault.code, "application/json", self._msg(fault))
                return
            if isinstance(res, Hijack):
                self._hijack(conn, entry, res)
                return
            status_code, ctype, out, extra = res
            if fault is None:
                self._send(conn, entry, status_code, ctype, out, extra)
                return
            k = fault.kind
            if k == "withhold":
                if fault.mode == "hold":
                    if fault.barrier:
                        fault.barrier.arrived.set()
                        fault.barrier.go.wait(60)
                    return
                if fault.mode == "reset":
                    self._abort(conn)
                    conn = None
                return
            if k == "reset_mid_response":
                raw = self._wire(status_code, ctype, out, extra)
                conn.sendall(raw[: len(raw) - max(1, len(out) // 2)])
                self._abort(conn)
                conn = None
                return
            if k == "reset_before_response_body":
                raw = self._wire(status_code, ctype, out, extra)
                conn.sendall(raw[: len(raw) - len(out)])
                self._abort(conn)
                conn = None
                return
            if k == "slow_body":
                raw = self._wire(status_code, ctype, out, extra)
                conn.sendall(raw[: len(raw) - len(out)])
                for i in range(len(out)):
                    conn.sendall(out[i:i + 1])
                    fault.barrier.arrived.set()
                    fault.barrier.go.wait(60)
                    fault.barrier.go.clear()
                    if self._stopped:
                        return
                entry["responded"] = True
                return
            if k == "malformed_json":
                self._send(conn, entry, fault.status or status_code, "application/json", fault.body, extra)
                return
            if k == "oversize_body":
                big = b'{"x": "' + b"a" * fault.n + b'"}' if not fault.ctype else b"a" * fault.n
                ctype = fault.ctype or "application/json"
                if fault.chunked:
                    head = ("HTTP/1.1 %d %s\r\nContent-Type: %s\r\nApi-Version: %s\r\n%s"
                            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                            % (status_code, REASONS.get(status_code, "X"), ctype, self.api_version,
                               "".join("%s: %s\r\n" % kv for kv in (extra or {}).items()))).encode()
                    conn.sendall(head)
                    for i in range(0, len(big), 8192):
                        part = big[i:i + 8192]
                        conn.sendall(b"%x\r\n" % len(part) + part + b"\r\n")
                    conn.sendall(b"0\r\n\r\n")
                    entry["responded"] = True
                else:
                    self._send(conn, entry, status_code, ctype, big, extra)
                return
            if k == "raw":
                conn.sendall(fault.data)
                entry["responded"] = True
                return
            if k == "wrong_content_type":
                self._send(conn, entry, status_code, fault.ctype, out, extra)
                return
            raise AssertionError("unknown fault %r" % k)
        except (OSError, ConnectionError):
            pass
        finally:
            with self._idle:
                self._active -= 1
                self._idle.notify_all()
            if conn is not None:
                self._conns.discard(conn)
                try:
                    conn.close()
                except OSError:
                    pass

    @staticmethod
    def _msg(fault):
        if fault.body is not None:
            return fault.body if isinstance(fault.body, bytes) else json.dumps(fault.body).encode()
        return json.dumps({"message": "scripted status %d" % fault.code}).encode()

    def _wire(self, code, ctype, body, extra=None):
        h = ["HTTP/1.1 %d %s" % (code, REASONS.get(code, "Status")), "Api-Version: %s" % self.api_version,
             "Content-Type: %s" % ctype, "Content-Length: %d" % len(body), "Connection: close",
             "Server: Docker/fake (linux)"]
        for k, v in (extra or {}).items():
            h.append("%s: %s" % (k, v))
        return ("\r\n".join(h) + "\r\n\r\n").encode("latin-1") + body

    def _send(self, conn, entry, code, ctype, body, extra=None):
        conn.sendall(self._wire(code, ctype, body, extra))
        entry["responded"] = True

    # ── routing ───────────────────────────────────────────────────────────────────────
    @staticmethod
    def _j(code, obj, extra=None):
        return code, "application/json", json.dumps(obj).encode(), extra

    def _err(self, code, msg):
        return self._j(code, {"message": msg})

    def _route(self, method, path, version, query, headers, body, entry):
        def q(name, default=None):
            v = query.get(name)
            return v[0] if v else default

        with self.cond:
            if path == "/_ping" and method in ("GET", "HEAD"):
                entry["executed"] = True
                return 200, "text/plain; charset=utf-8", b"OK", {"Api-Version": self.api_version}
            if path == "/version" and method == "GET":
                return self._j(200, {"Version": "29.0.0-fake", "ApiVersion": self.api_version,
                                     "MinAPIVersion": self.min_api, "Os": "linux", "Arch": "arm64"})
            if version is not None:
                v = tuple(int(x) for x in version.split("."))
                if v < tuple(int(x) for x in self.min_api.split(".")):
                    return self._err(400, "client version %s is too old. Minimum supported API version is %s"
                                     % (version, self.min_api))
                if v > tuple(int(x) for x in self.api_version.split(".")):
                    return self._err(400, "client version %s is too new. Maximum supported API version is %s"
                                     % (version, self.api_version))
            else:
                return self._err(404, "page not found")
            m = None

            def r(rx, meth):
                nonlocal m
                if method != meth:
                    return False
                m = re.fullmatch(rx, path)
                return m is not None

            if r(r"/info", "GET"):
                return self._j(200, {"ID": self.daemon_id, "Containers": len(self.containers),
                                     "SecurityOptions": ["name=rootless"], "CgroupVersion": "2",
                                     "Driver": "overlay2", "OSType": "linux", "Architecture": "aarch64"})
            if r(r"/images/(.+)/json", "GET"):
                img = self.images.get(m.group(1))
                if img is None:
                    return self._err(404, "No such image: %s" % m.group(1))
                return self._j(200, img)
            if r(r"/containers/create", "POST"):
                entry["executed"] = True
                st, ct, out = self._container_create(q("name"), json.loads(body or b"{}"))
                return st, ct, out, None
            if r(r"/containers/json", "GET"):
                return self._j(200, self._container_list(q("all") in ("1", "true"), q("filters")))
            if r(r"/containers/([0-9a-f]{12,64})/json", "GET"):
                c = self._find_container(m.group(1))
                return self._j(200, c) if c else self._err(404, "No such container: %s" % m.group(1))
            if r(r"/containers/([0-9a-f]{12,64})/attach", "POST"):
                c = self._find_container(m.group(1))
                if not c:
                    return self._err(404, "No such container: %s" % m.group(1))
                entry["executed"] = True
                return Hijack(c["Id"], q("stdin") in ("1", "true"))
            if r(r"/containers/([0-9a-f]{12,64})/start", "POST"):
                c = self._find_container(m.group(1))
                if not c:
                    return self._err(404, "No such container: %s" % m.group(1))
                entry["executed"] = True
                if c["State"]["Running"]:
                    return 304, "application/json", b"", None
                self._container_start(c["Id"])
                return 204, "application/json", b"", None
            if r(r"/containers/([0-9a-f]{12,64})/wait", "POST"):
                c = self._find_container(m.group(1))
                if not c:
                    return self._err(404, "No such container: %s" % m.group(1))
                while c["State"]["Running"] and not self._stopped:
                    self.cond.wait(0.2)
                return self._j(200, {"StatusCode": c["State"]["ExitCode"]})
            if r(r"/containers/([0-9a-f]{12,64})/kill", "POST"):
                c = self._find_container(m.group(1))
                if not c:
                    return self._err(404, "cannot kill container: %s: No such container: %s" % (m.group(1), m.group(1)))
                entry["executed"] = True
                if not c["State"]["Running"]:
                    return self._err(409, "Container %s is not running" % c["Id"])
                self._exit(c, 137)
                self.cond.notify_all()
                return 204, "application/json", b"", None
            if r(r"/containers/([0-9a-f]{12,64})", "DELETE"):
                c = self._find_container(m.group(1))
                if not c:
                    return self._err(404, "No such container: %s" % m.group(1))
                if c["State"]["Running"] and q("force") not in ("1", "true"):
                    return self._err(409, "cannot remove a running container")
                entry["executed"] = True
                self.names.pop(c["Name"].lstrip("/"), None)
                del self.containers[c["Id"]]
                self.cond.notify_all()
                return 204, "application/json", b"", None
            if r(r"/containers/([0-9a-f]{12,64})/archive", method):
                return self._archive(method, m.group(1), q("path"), body, entry)
            if r(r"/volumes/create", "POST"):
                entry["executed"] = True
                st, ct, _, out = self._volume_create(json.loads(body or b"{}"))
                return st, ct, out, None
            if r(r"/volumes/([^/]+)", "GET"):
                v = self.volumes.get(m.group(1))
                return self._j(200, v) if v else self._err(404, "get %s: no such volume" % m.group(1))
            if r(r"/volumes/([^/]+)", "DELETE"):
                name = m.group(1)
                if name not in self.volumes:
                    return self._err(404, "get %s: no such volume" % name)
                users = [c["Id"] for c in self.containers.values()
                         if any(b.split(":")[0] == name for b in c["HostConfig"].get("Binds") or [])]
                if users:
                    return self._err(409, "remove %s: volume is in use - %s" % (name, users))
                entry["executed"] = True
                del self.volumes[name]
                return 204, "application/json", b"", None
            if r(r"/system/df", "GET"):
                return self._j(200, {"Volumes": [
                    {"Name": n, "UsageData": {"Size": sum(len(f.get("data", b"")) for f in v["_files"].values()),
                                              "RefCount": 0}} for n, v in self.volumes.items()]})
            if r(r"/networks/create", "POST"):
                b = json.loads(body or b"{}")
                name = b.get("Name")
                if name in self.net_names and not self.allow_duplicate_networks:
                    return self._err(409, "network with name %s already exists" % name)
                entry["executed"] = True
                nid = self.new_id("n")
                self.networks[nid] = {"Id": nid, "Name": name, "Labels": b.get("Labels") or {},
                                      "Internal": bool(b.get("Internal")), "Driver": b.get("Driver", "bridge"),
                                      "Containers": {}}
                self.net_names[name] = nid
                return self._j(201, {"Id": nid, "Warning": ""})
            if r(r"/networks", "GET"):
                out = list(self.networks.values())
                f = self._filters(q("filters"))
                out = [n for n in out if self._match_filters(f, n["Name"], n["Labels"])]
                return self._j(200, out)
            if r(r"/networks/([0-9a-f]{12,64})", "GET"):
                n = self.networks.get(m.group(1))
                return self._j(200, n) if n else self._err(404, "network %s not found" % m.group(1))
            if r(r"/networks/([0-9a-f]{12,64})", "DELETE"):
                n = self.networks.get(m.group(1))
                if not n:
                    return self._err(404, "network %s not found" % m.group(1))
                entry["executed"] = True
                del self.networks[n["Id"]]
                self.net_names.pop(n["Name"], None)
                return 204, "application/json", b"", None
            return self._err(404, "page not found")

    # ── containers ────────────────────────────────────────────────────────────────────
    def _find_container(self, ident):
        if ident in self.containers:
            return self.containers[ident]
        for cid, c in self.containers.items():
            if len(ident) >= 12 and cid.startswith(ident):
                return c
        return None

    def _container_create(self, name, cfg):
        if name and name in self.names:
            cid = self.names[name]
            return (409, "application/json", json.dumps({"message": (
                'Conflict. The container name "/%s" is already in use by container "%s". You have to '
                "remove (or rename) that container to be able to reuse that name." % (name, cid))}).encode())
        image = cfg.get("Image")
        if image not in self.images:
            return 404, "application/json", json.dumps({"message": "No such image: %s" % image}).encode()
        cid = self.new_id("c")
        host = cfg.get("HostConfig") or {}
        self.containers[cid] = {
            "Id": cid, "Name": "/" + (name or cid[:12]), "Image": image, "Config": dict(cfg),
            "Created": "2026-12-07T09:00:00Z", "HostConfig": host,
            "State": {"Status": "created", "Running": False, "ExitCode": 0, "Pid": 0,
                      "StartedAt": "0001-01-01T00:00:00Z", "FinishedAt": "0001-01-01T00:00:00Z"},
            "Labels": cfg.get("Labels") or {}, "daemon_generation": self.generation,
        }
        self.containers[cid]["Config"]["Labels"] = cfg.get("Labels") or {}
        if name:
            self.names[name] = cid
        return 201, "application/json", json.dumps({"Id": cid, "Warnings": []}).encode()

    def _container_start(self, cid):
        c = self.containers[cid]
        c["State"].update({"Status": "running", "Running": True, "Pid": 4242,
                           "StartedAt": "2026-12-07T09:30:%02dZ" % (self.generation % 60)})

    @staticmethod
    def _filters(raw):
        if not raw:
            return {}
        f = json.loads(raw)
        out = {}
        for k, v in f.items():
            out[k] = list(v) if isinstance(v, list) else [x for x, on in v.items() if on]
        return out

    @staticmethod
    def _match_filters(f, name, labels):
        for want in f.get("label", []):
            k, _, v = want.partition("=")
            if k not in labels or (_ and labels[k] != v):
                return False
        names = f.get("name", [])
        if names and not any(n in name for n in names):
            return False
        return True

    def _container_list(self, all_, raw_filters):
        f = self._filters(raw_filters)
        out = []
        for c in self.containers.values():
            if not all_ and not c["State"]["Running"]:
                continue
            if not self._match_filters(f, c["Name"].lstrip("/"), c["Labels"]):
                continue
            if f.get("status") and c["State"]["Status"] not in f["status"]:
                continue
            out.append({"Id": c["Id"], "Names": [c["Name"]], "Image": c["Image"], "Labels": c["Labels"],
                        "State": c["State"]["Status"], "Status": c["State"]["Status"]})
        return out

    # ── volumes ───────────────────────────────────────────────────────────────────────
    def _volume_create(self, b):
        name = b.get("Name") or self.new_id("v")[:32]
        with self.lock:
            v = self.volumes.get(name)
            if v is None:
                v = {"Name": name, "Driver": b.get("Driver", "local"), "Labels": b.get("Labels") or {},
                     "Mountpoint": "/var/lib/docker/volumes/%s/_data" % name, "Scope": "local",
                     "CreatedAt": "2026-12-07T09:%02d:00Z" % (len(self.volumes) % 60),
                     "Options": b.get("DriverOpts"), "_files": {}}
                self.volumes[name] = v
            out = json.dumps({k: x for k, x in v.items() if not k.startswith("_")}).encode()
        return 201, "application/json", name, out

    # ── archive ───────────────────────────────────────────────────────────────────────
    def _mount_for(self, c, path):
        for b in c["HostConfig"].get("Binds") or []:
            parts = b.split(":")
            if len(parts) >= 2 and not parts[0].startswith("/"):
                dest = parts[1].rstrip("/") or "/"
                if path == dest or path.startswith(dest + "/"):
                    return self.volumes.get(parts[0]), dest, ("ro" in parts[2:])
        return None, None, False

    def _archive(self, method, ident, path, body, entry):
        c = self._find_container(ident)
        if not c:
            return self._err(404, "No such container: %s" % ident)
        if not path or not path.startswith("/"):
            return self._err(400, "path required")
        vol, dest, ro = self._mount_for(c, path)
        if vol is None:
            return self._err(404, "Could not find the file %s in container %s" % (path, c["Id"]))
        rel = path[len(dest):].strip("/")
        files = vol["_files"]
        node = files.get(rel) if rel else {"type": "dir", "mode": 0o755, "data": b""}
        if node is None:
            return self._err(404, "Could not find the file %s in container %s" % (path, c["Id"]))
        stat = {"name": os.path.basename(path.rstrip("/")) or "/", "size": len(node.get("data", b"")),
                "mode": (0o20000000000 if node["type"] == "dir" else 0) | node["mode"],
                "mtime": "2026-12-07T09:00:00Z", "linkTarget": node.get("link", "")}
        hdr = {"X-Docker-Container-Path-Stat": base64.b64encode(json.dumps(stat).encode()).decode()}
        if method == "HEAD":
            return 200, "application/x-tar", b"", hdr
        if method == "GET":
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tf:
                base = stat["name"]
                for r, n in sorted(files.items()):
                    if rel and not (r == rel or r.startswith(rel + "/")):
                        continue
                    nm = base + (r[len(rel):] if rel else "/" + r)
                    ti = tarfile.TarInfo(nm if rel else nm)
                    ti.mode = n["mode"]
                    if n["type"] == "dir":
                        ti.type = tarfile.DIRTYPE
                        tf.addfile(ti)
                    elif n["type"] == "symlink":
                        ti.type = tarfile.SYMTYPE
                        ti.linkname = n["link"]
                        tf.addfile(ti)
                    else:
                        ti.size = len(n["data"])
                        tf.addfile(ti, io.BytesIO(n["data"]))
            return 200, "application/x-tar", buf.getvalue(), hdr
        # PUT
        if ro:
            return self._err(400, "mounted volume is marked read-only")
        entry["executed"] = True
        if node["type"] == "file":
            return self._err(400, "extraction point is not a directory")
        if node["type"] == "symlink":
            self.escaped_writes.append((c["Id"], path))
        try:
            tf = tarfile.open(fileobj=io.BytesIO(body), mode="r")
            for ti in tf:
                if ".." in ti.name.split("/"):
                    return self._err(500, 'invalid entry name "%s"' % ti.name)
                if ti.islnk():
                    return self._err(404, "Could not find the file %s in container %s" % (path, c["Id"]))
                dst = (rel + "/" if rel else "") + ti.name.strip("/")
                dst = dst.strip("/")
                if ti.isdir():
                    files[dst] = {"type": "dir", "mode": ti.mode, "data": b""}
                elif ti.issym():
                    files[dst] = {"type": "symlink", "mode": ti.mode, "link": ti.linkname, "data": b""}
                elif ti.isreg():
                    files[dst] = {"type": "file", "mode": ti.mode, "data": tf.extractfile(ti).read()}
        except tarfile.TarError as e:
            return self._err(400, "bad tar: %s" % e)
        return 200, "application/json", b"", None

    # ── hijacked attach ───────────────────────────────────────────────────────────────
    def _hijack(self, conn, entry, h):
        conn.sendall(("HTTP/1.1 101 UPGRADED\r\nContent-Type: application/vnd.docker.raw-stream\r\n"
                      "Connection: Upgrade\r\nUpgrade: tcp\r\nApi-Version: %s\r\n\r\n" % self.api_version).encode())
        entry["responded"] = True
        data = b""
        if h.stdin:
            while True:
                d = conn.recv(65536)
                if not d:
                    break
                data += d
        entry["stdin_received"] = data
        raw = self.attach_output.get(h.cid)
        if raw is None:
            raw = self.frame(1, b"got:" + data) + self.frame(2, b"bye")
        conn.sendall(raw)

    @staticmethod
    def frame(stream, payload):
        return struct.pack(">BxxxI", stream, len(payload)) + payload
