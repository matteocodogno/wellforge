"""Derive the node-local Claude Code worker image from the published worker (WF-008C integration.md §7.7; operator
decision 2026-12-13, "GHCR bootstrap and harness provisioning").

`forge-node image derive-harness --harness claude-code` is a ROOT-ONLY, unattended provisioning command. Published images
stay harness-independent: the Claude Code binary is never pushed, saved, exported or tagged to any registry. Instead the
node installs the pinned, unmodified official release into a local image derived from the exact published worker:

A. as root, outside any container (the trusted provisioning side of the execution boundary):
   1. the release's `wellforge/worker-image-claude/definition.json` (its `harness` pin: version, platform, binary sha256 and
      size, signed-manifest sha256, signing-key fingerprint; mirrored by adapters/worker-image-claude/harness.lock.json),
      its Dockerfile (sha256 pinned by the definition) and the published worker's pin (`wellforge/worker-image-gate/
      definition.json` `published`: repository, platform-manifest digest, Id, gate_runtime_sha256), checked to agree;
   2. into a fresh root-owned 0700 directory, with bounded sizes and a deadline, over HTTPS from the official distribution
      host only (no proxy, no redirect elsewhere): the public key, `manifest.json`, `manifest.json.sig`;
   3. the key's fingerprint (`gpg --show-keys`, exactly one primary key, equal to the pin), the detached signature (`gpgv
      --status-fd`, a throwaway GNUPGHOME, VALIDSIG naming the pinned primary key, no BADSIG/ERRSIG/...), the manifest's
      sha256 and its `platforms.<platform>` checksum and size: each equal to the pin. gpg missing = refused;
   4. the binary, at most its pinned size, its sha256 equal to the pin. Opened read-only for phase B, never executed.
B. in a forked child dropped to the service identity (the rootless daemon and the protected state are the service's):
   5. the published worker present locally and verified under `images.adopt` (kind `worker`: the pinned repository and
      platform-manifest digest, the pinned Id and platform, WF-008A provenance and the gate runtime digest);
   6. ONE classic build (`POST /build`, no tag, no pull request of its own, network none, no cache) of exactly the pinned
      Dockerfile and the verified binary (re-hashed while it is streamed): `FROM <worker repository>@<platform digest>`,
      the binary at /usr/local/bin/claude root-owned 0755, DISABLE_AUTOUPDATER and DISABLE_UPDATES, provenance labels;
   7. the built image checked: its layers are exactly the base's plus one, same platform, updates disabled, the labels
      exactly the expected provenance; then the protected WF-008A record for the derived Id (with the harness fields)
      and `forgeworker.images.verify` against the harness definition (a refused record is removed again).

The only Engine API requests are ENGINE_ENDPOINTS: no push, save/get, export, load, commit, tag, pull or delete. Every
refusal is a NodeError (`artifact_unverified` with a `reason`, `runtime_unavailable`, `not_root`). Standard library only.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request

from forgeworker import dockerapi as D
from forgeworker import images as WI
from forgeworker.clock import Deadline, MonotonicClock
from forgeworker.errors import WorkerError

from . import images as IM
from .errors import NodeError

HARNESSES = {"claude-code": "worker-claude"}            # --harness -> the image kind it derives (never pulled)
CLAUDE_DIR = "worker-image-claude"
WORKER_DIR = "worker-image-gate"
DOWNLOAD_HOST = "downloads.claude.ai"
RELEASES_URL = "https://downloads.claude.ai/claude-code-releases"
KEY_URL = "https://downloads.claude.ai/keys/claude-code.asc"
GPG_PATHS = ("/usr/bin/gpg", "/bin/gpg")
GPGV_PATHS = ("/usr/bin/gpgv", "/bin/gpgv")
GPGCONF_PATHS = ("/usr/bin/gpgconf", "/bin/gpgconf")       # optional: stops any helper the throwaway home started
MAX_KEY = 64 * 1024
MAX_MANIFEST = 1024 * 1024
MAX_SIGNATURE = 64 * 1024
MAX_BINARY = 512 * 1024 * 1024
SOCKET_TIMEOUT_S = 60
DOWNLOAD_DEADLINE_S = 1800
GPG_TIMEOUT_S = 60
BUILD_TIMEOUT_S = 1800
BUILD_STREAM_CAP = 16 * 1024 * 1024
CHUNK = 1024 * 1024
UPDATE_ENV = ("DISABLE_AUTOUPDATER=1", "DISABLE_UPDATES=1")
# Every Engine API request derive-harness may make (method, path regex after the /v<api> prefix).
ENGINE_ENDPOINTS = (("GET", r"/_ping"), ("HEAD", r"/_ping"), ("GET", r"/version"), ("GET", r"/images/[^?]+/json"),
                    ("POST", r"/build"))
_ACTION = "fix what the reason names, then rerun `forge-node image derive-harness` as root"
_IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")


def _refused(reason, message, **detail):
    return NodeError("artifact_unverified", message, _ACTION, dict(detail, reason=reason))


def urls(pin):
    """The official distribution URLs of a harness pin (the lock file records the same)."""
    base = "%s/%s" % (RELEASES_URL, pin["version"])
    return {"key": KEY_URL, "manifest": base + "/manifest.json", "signature": base + "/manifest.json.sig",
            "binary": "%s/%s/claude" % (base, pin["platform"])}


# ── A. definitions ───────────────────────────────────────────────────────────────────────────────────────
def load_inputs(release_root, harness):
    """(claude definition, worker definition, worker publication pin, Dockerfile bytes), every agreement checked."""
    if harness not in HARNESSES:
        raise _refused("harness_unknown", "the harness is one of %s" % (sorted(HARNESSES),))
    paths = {"claude": os.path.join(release_root, CLAUDE_DIR, "definition.json"),
             "dockerfile": os.path.join(release_root, CLAUDE_DIR, "Dockerfile"),
             "worker": os.path.join(release_root, WORKER_DIR, "definition.json")}
    for what, p in paths.items():
        if not os.path.isfile(p):
            raise _refused("definition_missing", "this release has no %s file for the harness image" % what, path=p)
    try:
        claude = WI.load_definition(paths["claude"])
        worker = WI.load_definition(paths["worker"])
    except (OSError, ValueError, KeyError) as e:
        raise _refused("definition_invalid", "an image definition is unreadable: %s" % e) from None
    with open(paths["dockerfile"], "rb") as f:
        dockerfile = f.read(256 * 1024 + 1)
    pin = WI.harness_pin(claude)
    if pin is None or pin["name"] != harness:
        raise _refused("definition_mismatch", "the worker-claude definition pins no %s harness" % harness)
    if hashlib.sha256(dockerfile).hexdigest() != claude.dockerfile_sha256:
        raise _refused("definition_mismatch", "the harness Dockerfile is not the one its definition pins")
    published = IM.definition_published(paths["worker"])
    if published is None or WI.GATE_FIELD not in published:
        raise _refused("unpublished", "the published worker has no publication pin in this release: there is no exact base "
                       "to derive from")
    if not (worker.gate_runtime and claude.gate_runtime and sorted(worker.packages) == sorted(claude.packages)):
        raise _refused("definition_mismatch", "the harness definition is not the published worker's contract plus a harness")
    if (claude.base_image, claude.base_image_digest) != (published["repository"], published["manifest_digest"]):
        raise _refused("definition_mismatch", "the harness definition's base is not the published worker's pin "
                       "(repository and platform-manifest digest)",
                       base=[claude.base_image, claude.base_image_digest],
                       published=[published["repository"], published["manifest_digest"]])
    if not 0 < pin["binary_size"] <= MAX_BINARY:
        raise _refused("pin_invalid", "the pinned binary size is outside (0, %d]" % MAX_BINARY)
    return claude, worker, published, dockerfile


# ── A. download ──────────────────────────────────────────────────────────────────────────────────────────
def allowed_url(url):
    u = urllib.parse.urlsplit(url)
    try:
        port = u.port
    except ValueError:
        return False
    return (u.scheme == "https" and u.hostname == DOWNLOAD_HOST and port in (None, 443) and u.username is None
            and u.password is None and not u.query and not u.fragment)


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl):
            raise _refused("download_redirect", "a download redirected away from the official distribution",
                           host=urllib.parse.urlsplit(newurl).hostname)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_urlopen(url, timeout):
    """No proxy, no ambient configuration: the official host over HTTPS, the default certificate checks."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SameHostRedirect())
    return opener.open(urllib.request.Request(url, headers={"User-Agent": "wellforge-forgenode"}), timeout=timeout)


def download(urlopen, url, dirfd, name, cap, deadline, what):
    """Write `url` to a new owner-only file `name` in `dirfd`: at most `cap` bytes, before `deadline`. -> (size, sha256)."""
    if not allowed_url(url):
        raise _refused("download_url", "%s is not on the official distribution host" % what)
    if deadline.expired():
        raise _refused("download_timeout", "the download deadline expired before %s" % what)
    h, n = hashlib.sha256(), 0
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dirfd)
    try:
        with os.fdopen(fd, "wb") as out:
            resp = urlopen(url, SOCKET_TIMEOUT_S)
            try:
                final = resp.geturl() if hasattr(resp, "geturl") else url
                if not allowed_url(final):
                    raise _refused("download_redirect", "%s ended outside the official distribution" % what)
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise _refused("download_failed", "%s answered HTTP %s" % (what, status))
                declared = (getattr(resp, "headers", None) or {}).get("Content-Length")
                if declared is not None and str(declared).strip().isdigit() and int(declared) > cap:
                    raise _refused("download_too_large", "%s declares more than %d bytes" % (what, cap), what=what)
                while True:
                    if deadline.expired():
                        raise _refused("download_timeout", "the download deadline expired during %s" % what)
                    b = resp.read(min(CHUNK, cap + 1 - n))
                    if not b:
                        break
                    n += len(b)
                    if n > cap:
                        raise _refused("download_too_large", "%s is larger than %d bytes" % (what, cap), what=what)
                    h.update(b)
                    out.write(b)
            finally:
                resp.close()
    except NodeError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as e:     # urllib.error.URLError is an OSError
        raise _refused("download_failed", "the download of %s failed: %s" % (what, e), what=what) from None
    return n, h.hexdigest()


# ── A. signature ─────────────────────────────────────────────────────────────────────────────────────────
def find_tools(gpg_paths=GPG_PATHS, gpgv_paths=GPGV_PATHS, gpgconf_paths=GPGCONF_PATHS):
    """{"gpg", "gpgv"[, "gpgconf"]}: root-owned, not group/world-writable executables at fixed paths. gpg or gpgv missing =
    refused (fail closed); gpgconf is optional."""
    out = {}
    for name, paths in (("gpgconf", gpgconf_paths), ("gpg", gpg_paths), ("gpgv", gpgv_paths)):
        for p in paths:
            try:
                st = os.stat(p)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022 and st.st_mode & 0o111:
                out[name] = p
                break
        if name not in out and name != "gpgconf":
            raise _refused("gpg_missing", "%s is not installed: the release signature cannot be verified" % name,
                           hint="install gnupg and gpgv from the distribution, then retry")
    return out


def _gpg(run, argv, home):
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GNUPGHOME": home}
    try:
        p = run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=GPG_TIMEOUT_S, env=env, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise _refused("gpg_failed", "%s could not run: %s" % (os.path.basename(argv[0]), type(e).__name__)) from None
    return p.returncode, (p.stdout or b"").decode("utf-8", "replace")


def primary_fingerprints(colons):
    """The primary-key fingerprints of `gpg --with-colons` key listing output (an `fpr` right after each `pub`)."""
    out, after_pub = [], False
    for line in colons.splitlines():
        f = line.split(":")
        if f[0] == "pub":
            after_pub = True
        elif f[0] == "fpr" and after_pub:
            out.append(f[9] if len(f) > 9 else "")
            after_pub = False
        elif f[0] in ("sub", "sec", "ssb"):
            after_pub = False
    return out


_BAD_STATUS = ("BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG", "NO_PUBKEY", "FAILURE")


def check_status(status, fingerprint):
    """The gpgv `--status-fd` lines: one good, valid signature whose PRIMARY key is the pinned one, nothing bad."""
    lines = [ln.split() for ln in status.splitlines() if ln.startswith("[GNUPG:] ")]
    tags = [ln[1] for ln in lines if len(ln) > 1]
    bad = sorted({t for t in tags if t in _BAD_STATUS})
    if bad:
        raise _refused("bad_signature", "the manifest signature is not good", status=bad)
    valid = [ln for ln in lines if len(ln) > 1 and ln[1] == "VALIDSIG"]
    if tags.count("GOODSIG") != 1 or len(valid) != 1 or tags.count("NEWSIG") > 1:
        raise _refused("bad_signature", "the manifest does not carry exactly one good, valid signature")
    if len(valid[0]) < 12 or valid[0][11] != fingerprint:
        raise _refused("wrong_fingerprint", "the manifest is signed by another key than the pinned one",
                       primary=valid[0][11] if len(valid[0]) >= 12 else None)


def verify_signature(run, tools, workdir, fingerprint):
    """The key file's only primary key is the pinned one, and it made a good signature over manifest.json."""
    home = os.path.join(workdir, "gnupg")
    os.mkdir(home, 0o700)
    try:
        _verify_in(run, tools, workdir, home, fingerprint)
    finally:
        if tools.get("gpgconf"):
            with contextlib.suppress(NodeError):
                _gpg(run, [tools["gpgconf"], "--homedir", home, "--kill", "all"], home)


def _verify_in(run, tools, workdir, home, fingerprint):
    key, keyring = os.path.join(workdir, "key.asc"), os.path.join(workdir, "key.gpg")
    rc, out = _gpg(run, [tools["gpg"], "--batch", "--no-tty", "--homedir", home, "--with-colons", "--show-keys", key], home)
    fprs = primary_fingerprints(out)
    if rc != 0 or not fprs:
        raise _refused("bad_key", "the downloaded public key is not an OpenPGP key")
    if fprs != [fingerprint]:
        raise _refused("wrong_fingerprint", "the downloaded public key is not exactly the pinned signing key", keys=fprs)
    rc, _ = _gpg(run, [tools["gpg"], "--batch", "--no-tty", "--homedir", home, "--output", keyring, "--dearmor", key], home)
    if rc != 0 or not os.path.isfile(keyring):
        raise _refused("bad_key", "the public key could not be converted to a keyring")
    rc, status = _gpg(run, [tools["gpgv"], "--homedir", home, "--status-fd", "1", "--keyring", keyring,
                            os.path.join(workdir, "manifest.json.sig"), os.path.join(workdir, "manifest.json")], home)
    check_status(status, fingerprint)
    if rc != 0:
        raise _refused("bad_signature", "gpgv did not accept the manifest signature", exit_status=rc)


def check_manifest(data, pin):
    """manifest.json (already signature-checked and sha256-pinned) names this version and the pinned binary."""
    try:
        m = json.loads(data.decode("utf-8"))
        ent = m["platforms"][pin["platform"]]
        got = (m["version"], ent["checksum"], ent["size"])
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        raise _refused("manifest_mismatch", "the manifest has no entry for the pinned platform") from None
    if got != (pin["version"], pin["binary_sha256"], pin["binary_size"]):
        raise _refused("manifest_mismatch", "the manifest's version, checksum or size differs from the pin")


def fetch_verified(pin, workdir, *, urlopen, run, tools, clock):
    """Phase A in `workdir` (root-owned, 0700). -> the path of the verified binary."""
    u = urls(pin)
    deadline = Deadline(clock, DOWNLOAD_DEADLINE_S)
    dirfd = os.open(workdir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        download(urlopen, u["key"], dirfd, "key.asc", MAX_KEY, deadline, "the public key")
        _, msha = download(urlopen, u["manifest"], dirfd, "manifest.json", MAX_MANIFEST, deadline, "manifest.json")
        download(urlopen, u["signature"], dirfd, "manifest.json.sig", MAX_SIGNATURE, deadline, "manifest.json.sig")
        verify_signature(run, tools, workdir, pin["signing_fingerprint"])
        if msha != pin["manifest_sha256"]:
            raise _refused("manifest_mismatch", "the signed manifest is not the pinned manifest (sha256)", sha256=msha)
        with open(os.path.join(workdir, "manifest.json"), "rb") as f:
            check_manifest(f.read(MAX_MANIFEST + 1), pin)
        n, bsha = download(urlopen, u["binary"], dirfd, "claude", pin["binary_size"], deadline, "the binary")
        if (n, bsha) != (pin["binary_size"], pin["binary_sha256"]):
            raise _refused("binary_mismatch", "the binary is not the pinned one (size and sha256)", size=n, sha256=bsha)
    finally:
        os.close(dirfd)
    return os.path.join(workdir, "claude")


# ── B. the build context, streamed ───────────────────────────────────────────────────────────────────────
def _header(name, size, mode):
    ti = tarfile.TarInfo(name)
    ti.size, ti.mode, ti.uid, ti.gid, ti.uname, ti.gname, ti.mtime, ti.type = size, mode, 0, 0, "root", "root", 0, tarfile.REGTYPE
    return ti.tobuf(format=tarfile.USTAR_FORMAT, encoding="utf-8", errors="strict")


def _pad(n):
    return b"\0" * ((512 - n % 512) % 512)


class Context:
    """A tar of exactly `Dockerfile` (0644) and `claude` (root 0755, read from `fd`), streamed, the binary hashed as sent."""

    def __init__(self, dockerfile, fd, size):
        self.fd, self.size = fd, size
        self.head = _header("Dockerfile", len(dockerfile), 0o644) + dockerfile + _pad(len(dockerfile)) + _header("claude", size, 0o755)
        self.tail = _pad(size) + b"\0" * 1024
        self.length = len(self.head) + size + len(self.tail)
        self.sha = hashlib.sha256()

    def __iter__(self):
        yield self.head
        off = 0
        while off < self.size:
            b = os.pread(self.fd, min(CHUNK, self.size - off), off)
            if not b:
                raise _refused("binary_changed", "the verified binary shrank while it was sent")
            self.sha.update(b)
            off += len(b)
            yield b
        yield self.tail


def fd_sha256(fd, size):
    h, off = hashlib.sha256(), 0
    while True:
        b = os.pread(fd, CHUNK, off)
        if not b:
            break
        h.update(b)
        off += len(b)
        if off > size:
            break
    return off, h.hexdigest()


def _built_id(body):
    """The image Id a classic build's JSON stream reports (`aux.ID`), or None."""
    text, dec, i, got = body.decode("utf-8", "replace"), json.JSONDecoder(), 0, None
    while i < len(text):
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
        if i >= len(text):
            break
        try:
            obj, i = dec.raw_decode(text, i)
        except ValueError:
            return None
        aux = obj.get("aux") if isinstance(obj, dict) else None
        if isinstance(aux, dict) and isinstance(aux.get("ID"), str):
            got = aux["ID"]
    return got


def build(client, context, buildargs, clock):
    """ONE classic build of `context`: no tag (nothing is named for a registry), network none, no cache. -> the image Id."""
    query = {"dockerfile": "Dockerfile", "version": "1", "rm": "1", "forcerm": "1", "nocache": "1", "networkmode": "none",
             "buildargs": json.dumps(buildargs, sort_keys=True)}
    status, _ctype, body = IM._request(client, "POST", "/build", query, deadline=Deadline(clock, BUILD_TIMEOUT_S),
                                       cap=BUILD_STREAM_CAP, extra_headers={"Content-Type": "application/x-tar"},
                                       body=context, body_length=context.length)
    if status != 200:
        raise _refused("build_failed", "the daemon refused the build (HTTP %d)" % status, status=status)
    err = IM._stream_error(body)
    if err is not None:
        raise _refused("build_failed", "the build did not complete", daemon_message=err)
    image_id = _built_id(body)
    if not isinstance(image_id, str) or not _IMAGE_ID.match(image_id):
        raise _refused("build_failed", "the build reported no image Id")
    return image_id


# ── B. as the service identity ───────────────────────────────────────────────────────────────────────────
def derive_as_service(client, *, claude, worker, published, dockerfile, binary_fd, state_dir, builder_node_id, clock, now,
                      owners=None, allow_sticky=False):
    """Steps 5-7 (module docstring). -> the JSON-able result."""
    pin = WI.harness_pin(claude)
    ref = "%s@%s" % (published["repository"], published["manifest_digest"])
    base = IM.adopt(client, ref, state_dir=state_dir, definition=worker, kind="worker", published=published,
                    owners=owners, allow_sticky=allow_sticky, clock=clock)
    gate = published[WI.GATE_FIELD]
    if base.provenance.get(WI.GATE_FIELD) != gate:
        raise _refused("gate_runtime_mismatch", "the local published worker's gate runtime is not its publication record's")
    try:
        base_info = client.image_inspect(base.image_id, deadline=Deadline(clock, IM.INSPECT_TIMEOUT_S))
    except (WorkerError, D.DockerApiError) as e:
        raise NodeError("runtime_unavailable", "the base image cannot be inspected: %s" % e, _ACTION, {"reason": "inspect_failed"}) from None
    if fd_sha256(binary_fd, pin["binary_size"]) != (pin["binary_size"], pin["binary_sha256"]):
        raise _refused("binary_changed", "the verified binary changed before the build")
    prov = {"dockerfile_sha256": claude.dockerfile_sha256, "base_image_digest": published["manifest_digest"],
            "packages": sorted(base.provenance["packages"]),
            "build_time": datetime.datetime.fromtimestamp(now(), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "builder_node_id": builder_node_id, WI.GATE_FIELD: gate}
    prov.update(WI.harness_provenance(pin))
    args = {"WF_BASE_REF": ref, "WF_DOCKERFILE_SHA256": prov["dockerfile_sha256"],
            "WF_BASE_IMAGE_DIGEST": prov["base_image_digest"], "WF_PACKAGES": ",".join(prov["packages"]),
            "WF_BUILD_TIME": prov["build_time"], "WF_BUILDER_NODE_ID": builder_node_id, "WF_GATE_RUNTIME_SHA256": gate,
            "WF_HARNESS_NAME": pin["name"], "WF_HARNESS_VERSION": pin["version"],
            "WF_HARNESS_BINARY_SHA256": pin["binary_sha256"], "WF_HARNESS_MANIFEST_SHA256": pin["manifest_sha256"],
            "WF_HARNESS_SIGNING_FINGERPRINT": pin["signing_fingerprint"]}
    ctx = Context(dockerfile, binary_fd, pin["binary_size"])
    image_id = build(client, ctx, args, clock)
    if ctx.sha.hexdigest() != pin["binary_sha256"]:
        raise _refused("binary_changed", "the binary sent to the build is not the verified one")   # no record: unusable
    try:
        info = client.image_inspect(image_id, deadline=Deadline(clock, IM.INSPECT_TIMEOUT_S))
    except (WorkerError, D.DockerApiError) as e:
        raise NodeError("runtime_unavailable", "the derived image cannot be inspected: %s" % e, _ACTION, {"reason": "inspect_failed"}) from None
    layers = (info.get("RootFS") or {}).get("Layers") or []
    base_layers = (base_info.get("RootFS") or {}).get("Layers") or []
    if info.get("Id") != image_id or not base_layers or layers[:len(base_layers)] != base_layers or len(layers) != len(base_layers) + 1:
        raise _refused("base_mismatch", "the derived image is not the published worker plus exactly one layer")
    if (info.get("Os"), info.get("Architecture")) != (base_info.get("Os"), base_info.get("Architecture")):
        raise _refused("platform_mismatch", "the derived image is not the published worker's platform")
    cfg = info.get("Config") if isinstance(info.get("Config"), dict) else {}
    if not all(e in (cfg.get("Env") or []) for e in UPDATE_ENV):
        raise _refused("updates_enabled", "the derived image does not disable Claude Code's updates")
    labels = {k: v for k, v in (cfg.get("Labels") or {}).items() if str(k).startswith(WI.PROVENANCE_PREFIX)}
    if labels != WI.labels_for(prov):
        raise _refused("label_mismatch", "the derived image's provenance labels are not the expected ones")
    path = IM._write_record(state_dir, image_id, dict(prov, image_id=image_id), owners, allow_sticky)
    try:
        version = client.version(deadline=Deadline(clock, IM.INSPECT_TIMEOUT_S))
        verified = WI.verify(client, image_id, definition=claude, state_dir=state_dir,
                             platform=(version.get("Os"), version.get("Arch")), owners=owners, allow_sticky=allow_sticky,
                             deadline=Deadline(clock, IM.INSPECT_TIMEOUT_S), gate_runtime_sha256=gate)
    except BaseException as e:
        with contextlib.suppress(OSError):
            os.unlink(path)
        if isinstance(e, WorkerError) and e.code == "image_unverified":
            raise _refused(e.detail.get("reason", "image_unverified"), "WF-008A verification refused the derived image: %s"
                           % e.message, cause="image_unverified") from None
        if isinstance(e, (WorkerError, D.DockerApiError)):
            raise NodeError("runtime_unavailable", "the derived image could not be verified: %s" % e, _ACTION,
                            {"reason": "verify_failed"}) from None
        raise
    return {"image_id": verified.image_id, "record": path, "base": {"ref": ref, "image_id": base.image_id},
            "harness": pin["name"], "harness_version": pin["version"], "binary_sha256": pin["binary_sha256"],
            "manifest_sha256": pin["manifest_sha256"], "signing_fingerprint": pin["signing_fingerprint"],
            "gate_runtime_sha256": gate, "build_time": prov["build_time"]}


# ── the command ──────────────────────────────────────────────────────────────────────────────────────────
def derive(*, release_root, state_dir, service_uid, service_gid, socket_path, builder_node_id, harness="claude-code",
           euid=None, urlopen=None, run=None, tools=None, client_factory=None, as_service=None, clock=None, now=None,
           tmp_parent=None, owners=None, allow_sticky=False):
    """The whole derivation (module docstring). Root only. The seams (`urlopen`, `run`, `tools`, `client_factory`,
    `as_service`, `clock`, `now`, `tmp_parent`) exist for the deterministic tests; production passes none of them."""
    import time
    if (os.geteuid() if euid is None else euid) != 0:
        raise NodeError("not_root", "derive-harness downloads and verifies as root, outside any container",
                        "run as root (sudo forge-node image derive-harness --harness %s)" % harness)
    claude, worker, published, dockerfile = load_inputs(release_root, harness)
    pin = WI.harness_pin(claude)
    tools = tools if tools is not None else find_tools(GPG_PATHS, GPGV_PATHS)
    clock = clock or MonotonicClock()
    now = now or time.time
    parent = tmp_parent or ("/var/tmp" if os.path.isdir("/var/tmp") else None)
    workdir = tempfile.mkdtemp(prefix="forge-node-harness-", dir=parent)
    fd = None
    try:
        st = os.lstat(workdir)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise _refused("workdir_unsafe", "the download directory is not an owner-only directory of this identity")
        binary = fetch_verified(pin, workdir, urlopen=urlopen or _default_urlopen, run=run or subprocess.run, tools=tools,
                                clock=clock)
        fd = os.open(binary, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        if os.fstat(fd).st_size != pin["binary_size"]:
            raise _refused("binary_changed", "the verified binary changed size")

        def as_the_service():
            client = (client_factory or (lambda: D.DockerClient(os.path.realpath(socket_path),
                                                                 endpoint=D.EndpointPolicy([{"uid": os.geteuid()}]))))()
            return derive_as_service(client, claude=claude, worker=worker, published=published, dockerfile=dockerfile,
                                     binary_fd=fd, state_dir=state_dir, builder_node_id=builder_node_id, clock=clock,
                                     now=now, owners=owners, allow_sticky=allow_sticky)
        if as_service is None:
            from . import lifecycle as LC
            return LC.call_as_service(service_uid, service_gid, as_the_service)
        return as_service(service_uid, service_gid, as_the_service)
    finally:
        if fd is not None:
            os.close(fd)
        shutil.rmtree(workdir, ignore_errors=True)
