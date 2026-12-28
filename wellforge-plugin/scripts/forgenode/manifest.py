"""The pinned upstream artifacts (plan §3): `config/node/artifacts.json` validation, download, sha256 check and safe
extraction. Standard library only; Python >= 3.9.

Trust comes from the pinned sha256 and size, never from the transport: the host allowlist only narrows where bytes may
come from (review N7: both `sha256_sources` are GitHub-hosted, so they guard against transport and storage corruption,
not against a compromised upstream account).

Extraction never calls `tarfile.extract*`: every member is judged first and written by hand with `O_EXCL|O_NOFOLLOW`.
The result holds only regular files and directories (review B1): an in-tree symlink becomes a regular-file copy of its
target, and a directory symlink becomes a copy of the directory. Refusing directory symlinks would refuse the pinned
Lima 2.3.0 archive itself (`share/doc/lima/templates -> ../../lima/templates`); a copy keeps its layout, the size cap
bounds the duplication, and a link into its own ancestor (an endless copy) is refused as a cycle.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import tarfile
import unicodedata
import urllib.parse
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass

from .errors import NodeError
from .layout import PLATFORMS

SCHEMA = "wellforge-node-artifacts/1"
# github.com serves the release URL; the download redirects to one of the other two.
ALLOWED_HOSTS = frozenset({"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"})
# WF-008C G-C: the one PyPI file host, for the PyYAML wheel config/gate-runtime.json pins (no redirect is expected)
WHEEL_HOSTS = frozenset({"files.pythonhosted.org"})
MAX_WHEEL = 16 * 1024 * 1024              # the pinned wheel is ~0.8 MB; the pin carries no size, so this bounds the download
MAX_WHEEL_EXTRACT = 4 * 1024 * 1024       # the pure-Python package's uncompressed bytes
ARCHES = ("arm64", "x86_64")
EXTRACT_TO = {"python": ("darwin", "linux"), "lima": ("darwin",)}
MAX_MANIFEST = 64 * 1024
MAX_ARTIFACT = 256 * 1024 * 1024          # one compressed download
MAX_EXTRACT = 1024 * 1024 * 1024          # uncompressed bytes per archive, symlink copies included
MAX_MEMBERS = 20000
MAX_LINK_HOPS = 40
CHUNK = 1 << 20
TIMEOUT_S = 60

_KEYS = {"name", "version", "platform", "arch", "url", "size", "sha256", "sha256_sources", "extract_to",
         "strip_components"}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Artifact:
    name: str
    version: str
    platform: str
    arch: str
    url: str
    size: int
    sha256: str
    sha256_sources: tuple
    extract_to: str
    strip_components: int


def _invalid(message, **detail):
    return NodeError("config_invalid", message, "restore config/node/artifacts.json from the release commit", detail)


def _unverified(message, **detail):
    return NodeError("artifact_unverified", message,
                     "re-run `forge-node stage`; if it persists, the upstream artifact no longer matches its pin", detail)


def check_url(url, hosts=ALLOWED_HOSTS):
    """https on an allowlisted host, no credentials, no explicit port. Used for the pin and for every redirect."""
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return False
    return (u.scheme == "https" and (u.hostname or "") in hosts and port is None
            and u.username is None and u.password is None and "\\" not in url)


def _int(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def validate(doc):
    """The parsed manifest → tuple of `Artifact`. Closed keys at both levels; every field checked."""
    if not isinstance(doc, dict) or set(doc) != {"schema", "artifacts"} or doc.get("schema") != SCHEMA:
        raise _invalid("manifest must be {schema: %s, artifacts: [...]}" % SCHEMA)
    items = doc["artifacts"]
    if not isinstance(items, list) or not items:
        raise _invalid("artifacts must be a non-empty list")
    out, seen = [], set()
    for i, a in enumerate(items):
        if not isinstance(a, dict) or set(a) != _KEYS:
            got = sorted(a) if isinstance(a, dict) else type(a).__name__
            raise _invalid("artifact %d: keys must be exactly %s" % (i, sorted(_KEYS)), got=got)
        name, url = a["name"], a["url"]
        if not isinstance(name, str) or not _NAME.match(name):
            raise _invalid("artifact %d: bad name" % i)
        if not isinstance(a["version"], str) or not _VERSION.match(a["version"]):
            raise _invalid("artifact %s: bad version" % name)
        if a["platform"] not in PLATFORMS or a["arch"] not in ARCHES:
            raise _invalid("artifact %s: bad platform/arch" % name)
        if not isinstance(url, str) or not check_url(url):
            raise _invalid("artifact %s: url must be https on %s" % (name, sorted(ALLOWED_HOSTS)), url=url)
        if urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]) != name:
            raise _invalid("artifact %s: url does not name this artifact" % name)
        if not _int(a["size"], 1, MAX_ARTIFACT):
            raise _invalid("artifact %s: size must be 1..%d" % (name, MAX_ARTIFACT))
        if not isinstance(a["sha256"], str) or not _SHA.match(a["sha256"]):
            raise _invalid("artifact %s: sha256 must be 64 lowercase hex" % name)
        src = a["sha256_sources"]
        if (not isinstance(src, list) or len(src) != 2 or len(set(src)) != 2
                or not all(isinstance(s, str) and 0 < len(s) <= 300 for s in src)):
            raise _invalid("artifact %s: sha256_sources must be two distinct statements" % name)
        if a["extract_to"] not in EXTRACT_TO or a["platform"] not in EXTRACT_TO[a["extract_to"]]:
            raise _invalid("artifact %s: bad extract_to for %s" % (name, a["platform"]))
        if not _int(a["strip_components"], 0, 4):
            raise _invalid("artifact %s: strip_components must be 0..4" % name)
        key = (a["platform"], a["arch"], a["extract_to"])
        if key in seen:
            raise _invalid("artifact %s: a second %s artifact for %s/%s" % ((name,) + key[2:] + key[:2]))
        seen.add(key)
        out.append(Artifact(name, a["version"], a["platform"], a["arch"], url, a["size"], a["sha256"], tuple(src),
                            a["extract_to"], a["strip_components"]))
    return tuple(out)


def load(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise _invalid("cannot open the manifest: %s" % e.strerror, path=path)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise _invalid("the manifest is not a regular file", path=path)
        raw = f.read(MAX_MANIFEST + 1)
    if len(raw) > MAX_MANIFEST:
        raise _invalid("the manifest is larger than %d bytes" % MAX_MANIFEST, path=path)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise _invalid("the manifest is not JSON: %s" % e, path=path)
    return validate(doc)


def select(artifacts, platform, arch):
    """{extract_to: Artifact} for one platform: python everywhere, lima on darwin. Exactly the required set."""
    want = sorted(k for k, plats in EXTRACT_TO.items() if platform in plats)
    got = {a.extract_to: a for a in artifacts if a.platform == platform and a.arch == arch}
    if sorted(got) != want:
        raise NodeError("unsupported_platform", "no pinned %s artifacts for %s/%s" % (want, platform, arch),
                        "stage for a pinned platform", {"have": sorted(got)})
    return got


# ── download ─────────────────────────────────────────────────────────────────────────────────────────

def file_digest(path, limit):
    """(size, sha256 hex) of a regular file, reading at most `limit` + 1 bytes (None: not a regular file)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        h, n = hashlib.sha256(), 0
        while n <= limit:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
            n += len(b)
    return n, h.hexdigest()


def verify_file(path, artifact):
    """Refuse (`artifact_unverified`) unless `path` is a regular file of exactly the pinned size and sha256."""
    got = file_digest(path, artifact.size)
    if got != (artifact.size, artifact.sha256):
        raise _unverified("%s does not match its pinned size and sha256" % artifact.name, artifact=artifact.name,
                          size=None if got is None else got[0], sha256=None if got is None else got[1])


class _AllowlistRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def __init__(self, hosts=ALLOWED_HOSTS):
        super().__init__()
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not check_url(newurl, self.hosts):
            raise _unverified("redirect to a host outside the allowlist", host=urllib.parse.urlsplit(newurl).hostname)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_urlopen(url, timeout, hosts=ALLOWED_HOSTS):
    opener = urllib.request.build_opener(_AllowlistRedirect(hosts))
    return opener.open(urllib.request.Request(url, headers={"User-Agent": "wellforge-forgenode"}), timeout=timeout)


def fetch(artifact, cache_dir, *, urlopen=None):
    """The verified archive path in `cache_dir` (downloaded unless a verified copy is cached). A download larger than
    the pin, or one whose sha256 differs, is deleted and refused. `urlopen(url, timeout)` is the test seam."""
    return _download(artifact.name, artifact.url, artifact.sha256, cache_dir, size=artifact.size, limit=artifact.size,
                     hosts=ALLOWED_HOSTS, urlopen=urlopen)


def fetch_pinned(name, url, sha256, cache_dir, *, limit=MAX_WHEEL, hosts=WHEEL_HOSTS, urlopen=None):
    """WF-008C G-C: `fetch` for a file pinned by sha256 only (the PyYAML wheel of config/gate-runtime.json, whose pin
    carries no size): the same cache, allowlist, deadline and refusals, the download bounded by `limit`."""
    if not isinstance(sha256, str) or not _SHA.match(sha256) or not isinstance(name, str) or not _NAME.match(name):
        raise _unverified("the pin is malformed", artifact=name)
    if not isinstance(url, str) or not check_url(url, hosts) \
            or urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]) != name:
        raise _unverified("the pinned url is not https on %s naming %s" % (sorted(hosts), name), artifact=name)
    return _download(name, url, sha256, cache_dir, size=None, limit=limit, hosts=hosts, urlopen=urlopen)


def verify_pinned(path, name, sha256, limit=MAX_WHEEL):
    """Refuse (`artifact_unverified`) unless `path` is a regular file of at most `limit` bytes with the pinned sha256."""
    got = file_digest(path, limit)
    if got is None or got[0] > limit or got[1] != sha256:
        raise _unverified("%s does not match its pinned sha256" % name, artifact=name,
                          size=None if got is None else got[0], sha256=None if got is None else got[1])


def _download(name, url, sha256, cache_dir, *, size, limit, hosts, urlopen):
    os.makedirs(cache_dir, mode=0o700, exist_ok=True)
    final = os.path.join(cache_dir, sha256 + "-" + name)

    def ok(got):
        return got is not None and got[1] == sha256 and (got[0] == size if size is not None else got[0] <= limit)
    if os.path.lexists(final):
        if ok(file_digest(final, limit)):
            return final
        os.unlink(final)                                    # a corrupt cache entry is replaced, never trusted
    part = final + ".part"
    if os.path.lexists(part):
        os.unlink(part)
    h, n = hashlib.sha256(), 0
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            resp = urlopen(url, TIMEOUT_S) if urlopen else _default_urlopen(url, TIMEOUT_S, hosts)
            try:
                final_url = resp.geturl() if hasattr(resp, "geturl") else url
                if not check_url(final_url, hosts):
                    raise _unverified("download ended outside the allowlist", artifact=name)
                while True:
                    b = resp.read(CHUNK)
                    if not b:
                        break
                    n += len(b)
                    if n > limit:
                        raise _unverified("%s is larger than its pinned size" % name, artifact=name, size=limit)
                    h.update(b)
                    out.write(b)
            finally:
                resp.close()
        if not ok((n, h.hexdigest())):
            raise _unverified("%s does not match its pinned size and sha256" % name, artifact=name,
                              size=n, sha256=h.hexdigest())
        os.rename(part, final)
    except NodeError:
        _unlink_quiet(part)
        raise
    except (OSError, ValueError, http.client.HTTPException) as e:   # urllib.error.URLError is an OSError
        _unlink_quiet(part)
        raise _unverified("download of %s failed: %s" % (name, e), artifact=name)
    except BaseException:
        _unlink_quiet(part)
        raise
    return final


_WHEEL_MEMBER = re.compile(r"\A([A-Za-z_][A-Za-z0-9_]*)/([A-Za-z_][A-Za-z0-9_]*\.py)\Z")


def extract_wheel_package(path, dest, package, *, limit=MAX_WHEEL_EXTRACT):
    """WF-008C G-C: the pure-Python modules of one top-level package of a verified wheel (`<package>/*.py`, nothing
    else: no extension module, no data, no subpackage, no other package) written to `dest/` with O_EXCL|O_NOFOLLOW.
    Refuses (`artifact_unverified`) a symlink or duplicate member, an over-large package, or one without __init__.py.
    -> the sorted module file names."""
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as e:
        raise _unverified("the wheel is not a zip archive: %s" % e)
    with zf:
        picked, total = {}, 0
        for info in zf.infolist():
            m = _WHEEL_MEMBER.match(info.filename)
            if not m or m.group(1) != package:
                continue
            if stat.S_ISLNK(info.external_attr >> 16) or info.is_dir():
                raise _unverified("the wheel's %s is not a regular file" % info.filename)
            if m.group(2) in picked:
                raise _unverified("the wheel names %s twice" % info.filename)
            total += info.file_size
            if total > limit:
                raise _unverified("the wheel's %s package is larger than %d bytes" % (package, limit))
            picked[m.group(2)] = info
        if "__init__.py" not in picked:
            raise _unverified("the wheel has no %s/__init__.py" % package)
        os.makedirs(dest, mode=0o700, exist_ok=False)
        for fn in sorted(picked):
            info = picked[fn]
            with zf.open(info) as src:
                data = src.read(info.file_size + 1)
            if len(data) != info.file_size:
                raise _unverified("the wheel's %s/%s does not have its stated size" % (package, fn))
            fd = os.open(os.path.join(dest, fn), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(data)
    return sorted(picked)


def _unlink_quiet(path):
    try:
        os.unlink(path)
    except OSError:
        pass


# ── extraction ───────────────────────────────────────────────────────────────────────────────────────

def _refuse(reason, member, **extra):
    detail = {"reason": reason, "member": member}
    detail.update(extra)
    return _unverified("unsafe archive member (%s): %r" % (reason, member), **detail)


def _member_path(name, strip):
    """The member's in-tree path after `strip` leading components; '' for a consumed leading directory."""
    if not name or "\0" in name or "\\" in name or name.startswith("/"):
        raise _refuse("absolute_or_malformed", name)
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise _refuse("parent_reference", name)
    if any(ord(c) < 0x20 or c == "\x7f" for c in name):
        raise _refuse("control_character", name)
    return "/".join(parts[strip:])


def _resolve(links, rel):
    """Resolve `rel` inside the tree through the (virtual) link map; refuse an escape or a loop."""
    out, queue, hops = [], rel.split("/"), 0
    while queue:
        c = queue.pop(0)
        if c in ("", "."):
            continue
        if c == "..":
            if not out:
                raise _refuse("symlink_escapes_tree", rel)
            out.pop()
            continue
        out.append(c)
        cur = "/".join(out)
        if cur in links:
            hops += 1
            if hops > MAX_LINK_HOPS:
                raise _refuse("symlink_loop", rel)
            out = []                                        # link values are tree-relative (joined at record time)
            queue = links[cur].split("/") + queue
    return "/".join(out)


class _Budget:
    def __init__(self, limit):
        self.left = limit

    def take(self, n, member):
        if n > self.left:
            raise _refuse("size_cap", member)
        self.left -= n


def _write(dest, rel, src, mode, budget, member):
    path = os.path.join(dest, rel)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise _refuse("duplicate", member)
    with os.fdopen(fd, "wb") as out:
        while True:
            b = src.read(CHUNK)
            if not b:
                break
            budget.take(len(b), member)
            out.write(b)
    os.chmod(path, (mode & 0o777) | 0o600)                  # setuid/setgid/sticky never survive


def extract(archive, dest, strip_components, *, max_bytes=MAX_EXTRACT, max_members=MAX_MEMBERS):
    """Extract a .tar.gz into the NEW directory `dest`: only regular files and directories result. Returns counts."""
    os.mkdir(dest, 0o700)
    budget, links, kinds = _Budget(max_bytes), {}, {}
    try:
        tf = tarfile.open(archive, "r:gz")
    except (OSError, tarfile.TarError) as e:
        raise _unverified("not a gzip tar archive: %s" % e)
    fold = {} if _case_insensitive(dest) else None
    with tf:
        try:
            _members(tf, dest, strip_components, budget, links, kinds, max_members, fold)
        except (tarfile.TarError, EOFError, zlib.error) as e:
            raise _unverified("corrupt archive: %s" % e)
    resolved = _materialize(dest, links, kinds, budget)
    return {"links_resolved": resolved, "bytes": max_bytes - budget.left}


def _case_insensitive(d):
    """Does the filesystem under `d` fold case (APFS and HFS+ by default)?"""
    probe = os.path.join(d, ".wf-case-probe")
    os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    try:
        return os.path.lexists(os.path.join(d, ".WF-CASE-PROBE"))
    finally:
        os.unlink(probe)


def _check_fold(fold, rel, member):
    """On a case-folding filesystem two archive paths that differ only in case would silently merge, and the bundle
    (and its digest) would differ from a stage on a case-sensitive one: refuse instead (the Linux python-build-standalone
    terminfo tree has `E/Eterm` and `e/eterm`; stage Linux bundles on Linux, as CI does)."""
    parts = rel.split("/")
    for i in range(1, len(parts) + 1):
        p = "/".join(parts[:i])
        k = unicodedata.normalize("NFD", p).casefold()
        if fold.setdefault(k, p) != p:
            raise _refuse("case_collision", member, other=fold[k])


def _members(tf, dest, strip_components, budget, links, kinds, max_members, fold):
    n = 0
    for m in tf:
        n += 1
        if n > max_members:
            raise _refuse("member_cap", m.name)
        rel = _member_path(m.name, strip_components)
        if not rel:
            if m.isdir():
                continue
            raise _refuse("stripped_away", m.name)
        if rel in kinds:
            raise _refuse("duplicate", m.name)
        if fold is not None:
            _check_fold(fold, rel, m.name)
        parts = rel.split("/")
        for i in range(1, len(parts)):
            if kinds.get("/".join(parts[:i])) not in (None, "dir"):
                raise _refuse("path_through_non_directory", m.name)
        if m.isdir():
            os.makedirs(os.path.join(dest, rel), mode=0o700, exist_ok=True)
            kinds[rel] = "dir"
        elif m.isreg():
            if m.size > budget.left:
                raise _refuse("size_cap", m.name)
            src = tf.extractfile(m)
            _write(dest, rel, src, m.mode, budget, m.name)
            kinds[rel] = "file"
        elif m.issym():
            target = m.linkname
            if not target or target.startswith("/") or "\0" in target or "\\" in target:
                raise _refuse("symlink_absolute", m.name, target=target)
            if os.path.lexists(os.path.join(dest, rel)):
                raise _refuse("duplicate", m.name)
            base = _dirname(rel)
            if _escapes(base, target):
                raise _refuse("symlink_escapes_tree", m.name, target=target)
            links[rel] = (base + "/" + target) if base else target
            kinds[rel] = "link"
        elif m.islnk():
            raise _refuse("hard_link", m.name)
        else:
            raise _refuse("special_file", m.name, type=repr(m.type))


def _dirname(rel):
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def _escapes(base, target):
    depth = len(base.split("/")) if base else 0
    for c in target.split("/"):
        if c == "..":
            depth -= 1
            if depth < 0:
                return True
        elif c not in ("", "."):
            depth += 1
    return False


def _materialize(dest, links, kinds, budget):
    """Replace every recorded symlink by a regular-file (or directory) copy of its in-tree target."""
    # The link map is keyed by link path; values are tree-relative targets (already joined with the link's dir).
    vmap = {k: v for k, v in links.items()}
    pending = sorted(links)
    done = 0
    while pending:
        progress, left = False, []
        for rel in pending:
            target = _resolve(vmap, vmap[rel])
            src = os.path.join(dest, target) if target else dest
            try:
                st = os.lstat(src)
            except FileNotFoundError:
                raise _refuse("symlink_dangling", rel, target=links[rel])
            busy = [p for p in pending if p != rel and _under(p, target)]
            if stat.S_ISDIR(st.st_mode) and (busy or _under(rel, target)):
                left.append(rel)                            # its subtree still holds a link (or contains itself)
                continue
            out = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
            if stat.S_ISREG(st.st_mode):
                with open(src, "rb") as f:
                    _write(dest, rel, f, st.st_mode, budget, rel)
            elif stat.S_ISDIR(st.st_mode):
                _copy_tree(src, out, budget, rel)
            else:
                raise _refuse("special_file", rel)
            kinds[rel] = "file"
            done += 1
            progress = True
        if not progress:
            raise _refuse("symlink_cycle", left[0])
        pending = left
    return done


def _under(path, top):
    return top == "" or path == top or path.startswith(top + "/")


def _copy_tree(src, out, budget, member):
    os.mkdir(out, 0o700)
    for name in sorted(os.listdir(src)):
        s, d = os.path.join(src, name), os.path.join(out, name)
        st = os.lstat(s)
        if stat.S_ISDIR(st.st_mode):
            _copy_tree(s, d, budget, member)
        elif stat.S_ISREG(st.st_mode):
            budget.take(st.st_size, member)
            shutil.copyfile(s, d, follow_symlinks=False)
            os.chmod(d, (st.st_mode & 0o777) | 0o600)
        else:
            raise _refuse("special_file", member)
