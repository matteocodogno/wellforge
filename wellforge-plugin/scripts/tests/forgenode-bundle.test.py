#!/usr/bin/env python3
"""forgenode manifest, safe extraction and the deterministic bundle (WF-008B T2): plan §3 (manifest, extraction
refusals, bundle layout, SHA256SUMS, digest, release.json, determinism, dirty-source refusal), review B1 (no symlink or
special file in a bundle), §7 (the Lima template passes WF-008A `check_lima`).

Hermetic: synthetic tarballs built with `tarfile`, a fixture git repository, a fake `urlopen`; no network.
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import bundle as B  # noqa: E402
from forgenode import manifest as M  # noqa: E402
from forgenode.layout import RELEASE_SCHEMA  # noqa: E402
from forgeworker import closure as CL  # noqa: E402

C = T.Checker("forgenode-bundle")
ROOT = T.make_tmp()
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
PLUGIN = os.path.join(REPO, "wellforge-plugin")


def reason(err):
    return err.detail.get("reason") if err is not None else None


def tarball(path, members):
    """members: [(name, kind, payload, mode)], kind in file|dir|sym|lnk|fifo|chr."""
    with tarfile.open(path, "w:gz") as tf:
        for name, kind, payload, mode in members:
            ti = tarfile.TarInfo(name)
            ti.mode = mode
            ti.mtime = 0
            if kind == "file":
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))
                continue
            ti.type = {"dir": tarfile.DIRTYPE, "sym": tarfile.SYMTYPE, "lnk": tarfile.LNKTYPE,
                       "fifo": tarfile.FIFOTYPE, "chr": tarfile.CHRTYPE}[kind]
            if kind in ("sym", "lnk"):
                ti.linkname = payload
            tf.addfile(ti)
    return path


def f(name, data=b"x", mode=0o644):
    return (name, "file", data, mode)


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def walk_kinds(top):
    """{rel: 'file'|'dir'|other} using lstat (a symlink is reported as such)."""
    out = {}
    for dp, dns, fns in os.walk(top):
        for n in dns + fns:
            p = os.path.join(dp, n)
            m = os.lstat(p).st_mode
            out[os.path.relpath(p, top)] = "file" if stat.S_ISREG(m) else "dir" if stat.S_ISDIR(m) else "other"
    return out


# ── 1. the real manifest and validation ────────────────────────────────────────────────────────────
print("# manifest")
real = M.load(os.path.join(PLUGIN, "config", "node", "artifacts.json"))
C.check("real manifest: four pinned artifacts", len(real), 4)
C.check("darwin/arm64 needs python and lima", sorted(M.select(real, "darwin", "arm64")), ["lima", "python"])
C.check("linux/x86_64 needs python only", sorted(M.select(real, "linux", "x86_64")), ["python"])
C.check("linux/arm64 needs python only", sorted(M.select(real, "linux", "arm64")), ["python"])
C.raises("no pin for darwin/x86_64", "unsupported_platform", lambda: M.select(real, "darwin", "x86_64"))
C.check("every pin records two sha256 sources", {len(a.sha256_sources) for a in real}, {2})
C.check("python version is the PBS build", {a.version for a in real if a.extract_to == "python"}, {"cpython-3.13.18+20261208"})
C.check("lima version", [a.version for a in real if a.extract_to == "lima"], ["2.3.0"])

for desc, url, ok in [
    ("github release url", "https://github.com/o/r/releases/download/v1/a.tar.gz", True),
    ("redirect host release-assets", "https://release-assets.githubusercontent.com/x?sig=1", True),
    ("redirect host objects", "https://objects.githubusercontent.com/x", True),
    ("plain http refused", "http://github.com/o/r/a.tar.gz", False),
    ("foreign host refused", "https://evil.example/a.tar.gz", False),
    ("suffix trick refused", "https://github.com.evil.example/a.tar.gz", False),
    ("explicit port refused", "https://github.com:8443/a.tar.gz", False),
    ("userinfo refused", "https://u:p@github.com/a.tar.gz", False),
    ("garbage port refused", "https://github.com:x/a", False),
]:
    C.check("host allowlist: " + desc, M.check_url(url), ok)


def art_doc(**over):
    a = {"name": "a.tar.gz", "version": "1.0", "platform": "linux", "arch": "x86_64",
         "url": "https://github.com/o/r/releases/download/v1/a.tar.gz", "size": 10, "sha256": "0" * 64,
         "sha256_sources": ["SHA256SUMS", "API digest"], "extract_to": "python", "strip_components": 1}
    a.update(over)
    return {"schema": M.SCHEMA, "artifacts": [a]}


C.check("a valid synthetic manifest", len(M.validate(art_doc())), 1)
for desc, doc in [
    ("unknown artifact key", dict(art_doc(), artifacts=[dict(art_doc()["artifacts"][0], executables=["x"])])),
    ("missing key", dict(art_doc(), artifacts=[{k: v for k, v in art_doc()["artifacts"][0].items() if k != "size"}])),
    ("unknown top-level key", dict(art_doc(), extra=1)),
    ("wrong schema", dict(art_doc(), schema="x/1")),
    ("http url", art_doc(url="http://github.com/o/r/releases/download/v1/a.tar.gz")),
    ("foreign host", art_doc(url="https://example.com/a.tar.gz")),
    ("url names another file", art_doc(url="https://github.com/o/r/releases/download/v1/b.tar.gz")),
    ("uppercase sha256", art_doc(sha256="A" * 64)),
    ("short sha256", art_doc(sha256="0" * 63)),
    ("zero size", art_doc(size=0)),
    ("oversize pin", art_doc(size=M.MAX_ARTIFACT + 1)),
    ("bool size", art_doc(size=True)),
    ("one sha256 source", art_doc(sha256_sources=["SHA256SUMS"])),
    ("two identical sources", art_doc(sha256_sources=["x", "x"])),
    ("lima on linux", art_doc(extract_to="lima")),
    ("unknown extract_to", art_doc(extract_to="etc")),
    ("bad version", art_doc(version="../1")),
    ("bad arch", art_doc(arch="ppc64le")),
    ("strip too deep", art_doc(strip_components=9)),
]:
    C.raises("manifest refused: " + desc, "config_invalid", lambda d=doc: M.validate(d))
dup = art_doc()
dup["artifacts"].append(dict(dup["artifacts"][0]))
C.raises("manifest refused: two python artifacts for one platform", "config_invalid", lambda: M.validate(dup))
e = C.raises("a redirect off the allowlist is refused", "artifact_unverified",
             lambda: M._AllowlistRedirect().redirect_request(urllib.request.Request("https://github.com/x"), None, 302,
                                                             "Found", {}, "https://evil.example/x"))

# ── 2. fetch: bounded, verified, mismatch deleted ──────────────────────────────────────────────────
print("# fetch")
PAYLOAD = b"synthetic artifact bytes " * 40
A = M.validate(art_doc(size=len(PAYLOAD), sha256=hashlib.sha256(PAYLOAD).hexdigest()))[0]


class Resp:
    def __init__(self, data, url):
        self.data, self.url, self.pos = data, url, 0

    def read(self, n):
        b = self.data[self.pos:self.pos + n]
        self.pos += len(b)
        return b

    def geturl(self):
        return self.url

    def close(self):
        pass


calls = []


def opener(data, url=None):
    def urlopen(u, timeout):
        calls.append(u)
        return Resp(data, url or u)
    return urlopen


cache = os.path.join(ROOT, "cache")
p = M.fetch(A, cache, urlopen=opener(PAYLOAD))
C.check("fetch returns the verified file", sha(p), A.sha256)
C.check("cache dir is private", T.mode(cache), 0o700)
n = len(calls)
C.check("a verified cache entry is reused", (M.fetch(A, cache, urlopen=opener(b"never read")), len(calls)), (p, n))
with open(p, "wb") as fh:
    fh.write(b"corrupt")
C.check("a corrupt cache entry is replaced by a verified download", sha(M.fetch(A, cache, urlopen=opener(PAYLOAD))), A.sha256)
os.unlink(p)
bad = PAYLOAD[:-1] + b"!"
e = C.raises("sha256 mismatch refused", "artifact_unverified", lambda: M.fetch(A, cache, urlopen=opener(bad)))
C.check("mismatch leaves nothing in the cache", sorted(os.listdir(cache)), [])
C.raises("oversize download refused", "artifact_unverified", lambda: M.fetch(A, cache, urlopen=opener(PAYLOAD + b"more")))
C.check("oversize leaves nothing in the cache", sorted(os.listdir(cache)), [])
C.raises("short download refused", "artifact_unverified", lambda: M.fetch(A, cache, urlopen=opener(PAYLOAD[:10])))
C.raises("a final URL off the allowlist is refused", "artifact_unverified",
         lambda: M.fetch(A, cache, urlopen=opener(PAYLOAD, "https://evil.example/a.tar.gz")))
C.check("off-allowlist leaves nothing in the cache", sorted(os.listdir(cache)), [])


def refusing(u, timeout):
    raise urllib.error.URLError("no route")


C.raises("a network error is artifact_unverified", "artifact_unverified", lambda: M.fetch(A, cache, urlopen=refusing))
C.raises("verify_file refuses a wrong file", "artifact_unverified",
         lambda: M.verify_file(tarball(os.path.join(ROOT, "other.tgz"), [f("x")]), A))

# ── 3. extraction ──────────────────────────────────────────────────────────────────────────────────
print("# extract")
X = os.path.join(ROOT, "x")
os.mkdir(X)
_n = [0]


def try_extract(members, strip=0, **kw):
    _n[0] += 1
    arc = tarball(os.path.join(X, "a%d.tgz" % _n[0]), members)
    dest = os.path.join(X, "d%d" % _n[0])
    return M.extract(arc, dest, strip, **kw), dest


for desc, members, why in [
    ("absolute path", [f("/etc/evil")], "absolute_or_malformed"),
    ("parent reference", [f("../evil")], "parent_reference"),
    ("nested parent reference", [f("a/../../evil")], "parent_reference"),
    ("character device", [("dev", "chr", None, 0o644)], "special_file"),
    ("FIFO", [("fifo", "fifo", None, 0o644)], "special_file"),
    ("hard link", [f("a"), ("b", "lnk", "a", 0o644)], "hard_link"),
    ("absolute symlink", [("l", "sym", "/etc/passwd", 0o777)], "symlink_absolute"),
    ("symlink escaping the tree", [f("a/x"), ("a/l", "sym", "../../outside", 0o777)], "symlink_escapes_tree"),
    ("symlink loop", [("a", "sym", "b", 0o777), ("b", "sym", "a", 0o777)], "symlink_loop"),
    ("dangling symlink", [("l", "sym", "missing", 0o777)], "symlink_dangling"),
    ("directory symlink into its own ancestor", [f("a/x"), ("a/up", "sym", "..", 0o777)], "symlink_cycle"),
    ("duplicate member", [f("a", b"1"), f("a", b"2")], "duplicate"),
    ("a member written through a symlink", [f("real/x"), ("l", "sym", "real", 0o777), f("l/y")], "path_through_non_directory"),
    ("a file stripped away", [f("top")], "stripped_away"),
    ("a control character in a name", [f("a\nb")], "control_character"),
]:
    strip = 1 if why == "stripped_away" else 0
    e = C.raises("unsafe tar refused: " + desc, "artifact_unverified", lambda m=members, s=strip: try_extract(m, s))
    C.check("unsafe tar reason: " + desc, reason(e), why)

C.check("size cap refuses an oversize member", reason(C.raises("size cap", "artifact_unverified",
        lambda: try_extract([f("big", b"y" * 5000)], max_bytes=4096))), "size_cap")
C.check("size cap counts symlink copies", reason(C.raises("size cap with copies", "artifact_unverified",
        lambda: try_extract([f("a", b"y" * 3000), ("b", "sym", "a", 0o777)], max_bytes=4096))), "size_cap")
C.check("member cap", reason(C.raises("member cap", "artifact_unverified",
        lambda: try_extract([f("a"), f("b"), f("c")], max_members=2))), "member_cap")
probe = os.path.join(X, "probe")
os.mkdir(probe)
if M._case_insensitive(probe):      # macOS default (APFS): paths differing only in case would merge silently
    for desc, members in [("files", [f("t/E", b"1"), f("t/e", b"2")]), ("directories", [f("D/a"), f("d/b")])]:
        C.check("case-folding filesystem: %s differing only in case are refused" % desc, reason(C.raises(
            "case collision " + desc, "artifact_unverified", lambda m=members: try_extract(m))), "case_collision")
else:                               # Linux: both are kept, as on the installed node
    C.check("case-sensitive filesystem: both names are kept",
            sorted(walk_kinds(try_extract([f("t/E", b"1"), f("t/e", b"2")])[1])), ["t", "t/E", "t/e"])
C.raises("not a gzip tar","artifact_unverified", lambda: M.extract(os.path.join(ROOT, "cache"), os.path.join(X, "nz"), 0))

res, d = try_extract([
    f("top/bin/tool", b"#!tool", 0o4755),
    f("top/lib/data", b"data", 0o2644),
    ("top/bin/alias", "sym", "tool", 0o777),
    ("top/bin/chain", "sym", "alias", 0o777),
    f("top/share/a/term", b"terminfo"),
    ("top/share/b/term-link", "sym", "../a/term", 0o777),
    ("top/doc/tmpl", "sym", "../share/a", 0o777),
    ("top/sticky", "dir", None, 0o1777),
], strip=1)
kinds = walk_kinds(d)
C.check("extraction leaves only files and directories", sorted(set(kinds.values())), ["dir", "file"])
C.check("file symlink becomes a regular copy", open(os.path.join(d, "bin", "alias"), "rb").read(), b"#!tool")
C.check("symlink chains resolve", open(os.path.join(d, "bin", "chain"), "rb").read(), b"#!tool")
C.check("relative cross-directory link resolves", open(os.path.join(d, "share", "b", "term-link"), "rb").read(), b"terminfo")
C.check("directory symlink becomes a copied directory", (kinds.get("doc/tmpl"), kinds.get("doc/tmpl/term")), ("dir", "file"))
C.check("links resolved count", res["links_resolved"], 4)
C.check("setuid stripped", T.mode(os.path.join(d, "bin", "tool")) & 0o7000, 0)
C.check("setgid stripped", T.mode(os.path.join(d, "lib", "data")) & 0o7000, 0)
C.check("a copy keeps the target's executable bit, never setuid", T.mode(os.path.join(d, "bin", "alias")), 0o755)
C.check("strip_components removed the top directory", sorted(os.listdir(d)), ["bin", "doc", "lib", "share", "sticky"])
C.check("PAX-free leading ./ names are accepted", sorted(walk_kinds(try_extract([("./", "dir", None, 0o755), f("./bin/x")])[1])),
        ["bin", "bin/x"])

# ── 4. the bundle, from a fixture repository ───────────────────────────────────────────────────────
print("# bundle")
FX = os.path.join(ROOT, "repo")
ART = os.path.join(ROOT, "art")
os.mkdir(ART)


def git(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", FX, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args),
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env).stdout.decode().strip()


def write(rel, data, mode=0o644):
    p = os.path.join(FX, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data)
    os.chmod(p, mode)
    return p


py_tgz = tarball(os.path.join(ART, "py.tar.gz"), [
    f("python/bin/python3.13", b"\x7fELF fake interpreter", 0o755),
    ("python/bin/python3", "sym", "python3.13", 0o777),
    f("python/lib/python3.13/os.py", b"# os\n"),
    f("python/lib/python3.13/__pycache__/os.cpython-313.pyc", b"pyc"),
    f("python/lib/python3.13/site-packages/evil.pth", b"import os\n"),
    f("python/lib/libpython3.13.so.1.0", b"lib", 0o4755),
    ("python/lib/libpython3.13.so", "sym", "libpython3.13.so.1.0", 0o777),
    f("python/share/terminfo/a/xterm", b"ti"),
    ("python/share/terminfo/x/xterm", "sym", "../a/xterm", 0o777),
])
lima_tgz = tarball(os.path.join(ART, "lima.tar.gz"), [
    ("./", "dir", None, 0o755),
    f("./bin/limactl", b"\xcf\xfa\xed\xfe fake limactl", 0o755),
    f("./share/lima/templates/default.yaml", b"images: []\n"),
    ("./share/doc/lima/templates", "sym", "../../lima/templates", 0o777),
])


def pin(name, path, platform, arch, extract_to, strip):
    return {"name": name, "version": {"python": "cpython-3.13.18+20261208", "lima": "2.3.0"}[extract_to],
            "platform": platform, "arch": arch, "url": "https://github.com/o/r/releases/download/v1/" + name,
            "size": os.path.getsize(path), "sha256": sha(path), "sha256_sources": ["SHA256SUMS", "API digest"],
            "extract_to": extract_to, "strip_components": strip}


FILES = {"cpython-darwin.tar.gz": py_tgz, "cpython-linux.tar.gz": py_tgz, "lima.tar.gz": lima_tgz}
manifest_doc = {"schema": M.SCHEMA, "artifacts": [
    pin("cpython-darwin.tar.gz", py_tgz, "darwin", "arm64", "python", 1),
    pin("cpython-linux.tar.gz", py_tgz, "linux", "x86_64", "python", 1),
    pin("lima.tar.gz", lima_tgz, "darwin", "arm64", "lima", 0),
]}

os.makedirs(FX)
git("init", "-q")
write(".gitignore", b"__pycache__/\n")
write("wellforge-plugin/.claude-plugin/plugin.json", b'{"name": "wellforge", "version": "9.8.7"}\n')
write("wellforge-plugin/scripts/forge-node.py", b"# stand-in for T8\n", 0o755)
write("wellforge-plugin/scripts/forge-worker.py", b"# worker\n", 0o755)
write("wellforge-plugin/scripts/forge-run.py", b"# run\n")
write("wellforge-plugin/scripts/forge-sched.py", b"# sched\n")
write("wellforge-plugin/scripts/forgesched/__init__.py", b"")
write("wellforge-plugin/scripts/forgenode/__init__.py", b"")
write("wellforge-plugin/scripts/forgenode/evil.pth", b"import os\n")
write("wellforge-plugin/scripts/forgeworker/__init__.py", b"")
write("wellforge-plugin/scripts/forgeworker/__pycache__/x.cpython-313.pyc", b"ignored")
write("wellforge-plugin/scripts/forgerun/__init__.py", b"")
write("wellforge-plugin/scripts/forgerun/migrations.py", b"X = 1\nSCHEMA_VERSION = 2\n")
write("wellforge-plugin/scripts/unrelated.py", b"# not staged\n")
write("wellforge-plugin/config/node/artifacts.json", json.dumps(manifest_doc, indent=2).encode())
write("wellforge-plugin/config/node/lima/wellforge-node.yaml",
      open(os.path.join(PLUGIN, "config", "node", "lima", "wellforge-node.yaml"), "rb").read())
write("adapters/worker-image/definition.json", b'{"image": "synthetic"}\n')
write("adapters/worker-image-claude/definition.json", b'{"image": "synthetic-claude"}\n')     # WF-008C I4
write("adapters/worker-image-claude/Dockerfile", b"FROM synthetic\n")     # WF-008C §7.7: derive-harness builds it on the node
write("adapters/worker-image-gate/definition.json", b'{"image": "synthetic-gate"}\n')     # WF-008C §7.6: the published worker
write("adapters/egress-image/definition.json", b'{"image": "synthetic-enforcement"}\n')     # WF-008C I4
git("add", "-A")
git("commit", "-q", "-m", "fixture")
HEAD = git("rev-parse", "HEAD")


def fake_fetch(artifact, cache_dir):
    return FILES[artifact.name]


OUT = os.path.join(ROOT, "out")
os.mkdir(OUT)


def stage(name, platform="darwin", arch="arm64", fetch=fake_fetch):
    return B.stage(os.path.join(OUT, name), platform=platform, arch=arch, repo_root=FX,
                   cache_dir=os.path.join(ROOT, "stage-cache"), fetch=fetch)


r1 = stage("one")
r2 = stage("two")
C.check("determinism: staging twice gives the same digest", r1["digest"], r2["digest"])
C.check("determinism: identical SHA256SUMS bytes", open(os.path.join(r1["out"], "SHA256SUMS"), "rb").read(),
        open(os.path.join(r2["out"], "SHA256SUMS"), "rb").read())
C.check("digest = sha256(SHA256SUMS)", B.digest_of(r1["out"]), r1["digest"])
C.check("release_id = version-digest12", r1["release_id"], "9.8.7-" + r1["digest"][:12])
b1 = r1["out"]

kinds = walk_kinds(b1)
C.check("B1: the bundle holds only regular files and directories", sorted(set(kinds.values())), ["dir", "file"])
C.check("layout: top level", sorted(os.listdir(b1)), ["SHA256SUMS", "lima", "python", "release.json", "wellforge"])
C.check("python3 symlink became a copy of python3.13", open(os.path.join(b1, "python/bin/python3"), "rb").read(),
        b"\x7fELF fake interpreter")
C.check("lima's directory symlink became a directory", kinds.get("lima/share/doc/lima/templates/default.yaml"), "file")
C.check("no __pycache__, .pyc, .pth or pyvenv.cfg", [k for k in kinds if B.excluded(k)], [])
C.check("sources staged under wellforge/", sorted(k for k, v in kinds.items() if k.startswith("wellforge/") and v == "file"), [
    "wellforge/config/node/artifacts.json", "wellforge/config/node/lima/wellforge-node.yaml",
    "wellforge/egress-image/definition.json", "wellforge/forge-node.py", "wellforge/forge-run.py", "wellforge/forge-sched.py", "wellforge/forge-worker.py",
    "wellforge/forgenode/__init__.py", "wellforge/forgerun/__init__.py", "wellforge/forgerun/migrations.py",
    "wellforge/forgesched/__init__.py", "wellforge/forgeworker/__init__.py",
    "wellforge/worker-image-claude/Dockerfile", "wellforge/worker-image-claude/definition.json", "wellforge/worker-image-gate/definition.json",
    "wellforge/worker-image/definition.json"])
C.check("WF-008C I4: the history verifier's definition is optional until it lands (not staged while absent)",
        "wellforge/history-verifier-image/definition.json" in kinds, False)

rel = json.load(open(os.path.join(b1, "release.json")))
C.check("release.json keys (plan §3)", sorted(rel), sorted([
    "schema", "wellforge_version", "wellforge_commit", "platform", "arch", "artifacts", "sources", "executables",
    "python_version", "lima_version", "store_schema_version"]))
C.check("release.json values", (rel["schema"], rel["wellforge_version"], rel["wellforge_commit"], rel["platform"], rel["arch"],
                                rel["python_version"], rel["lima_version"], rel["store_schema_version"]),
        (RELEASE_SCHEMA, "9.8.7", HEAD, "darwin", "arm64", "cpython-3.13.18+20261208", "2.3.0", 2))
# the named entry points plus every artifact file the (fixture) upstream tarball marks executable
C.check("release.json executables", rel["executables"], [
    "lima/bin/limactl", "python/bin/python3", "python/bin/python3.13", "python/lib/libpython3.13.so",
    "python/lib/libpython3.13.so.1.0", "wellforge/forge-node.py", "wellforge/forge-run.py",
    "wellforge/forge-worker.py"])
C.check("release.json artifacts", [(a["extract_to"], a["sha256"]) for a in rel["artifacts"]],
        [("lima", sha(lima_tgz)), ("python", sha(py_tgz))])
C.true("release.json never contains the digest", r1["digest"][:12] not in open(os.path.join(b1, "release.json")).read())

modes = {}
for k, v in kinds.items():
    modes.setdefault((v, T.mode(os.path.join(b1, k))), []).append(k)
C.check("canonical modes: dirs 0755, files 0644, executables 0755", sorted(modes), [("dir", 0o755), ("file", 0o644), ("file", 0o755)])
C.check("exactly the executables are 0755", sorted(modes[("file", 0o755)]), rel["executables"])
C.check("bundle root is 0755", T.mode(b1), 0o755)

lines = open(os.path.join(b1, "SHA256SUMS"), "rb").read().decode().splitlines()
paths = [ln.split("  ./", 1)[1] for ln in lines]
C.check("SHA256SUMS lists every regular file but itself", sorted(paths), sorted(k for k, v in kinds.items() if v == "file" and k != "SHA256SUMS"))
C.check("SHA256SUMS is sorted bytewise", paths, sorted(paths, key=lambda s: s.encode()))
C.true("SHA256SUMS line format", all(len(ln.split("  ./")[0]) == 64 and ln.split("  ./")[0] == sha(os.path.join(b1, p))
                                    for ln, p in zip(lines, paths)))
C.true("release.json is covered by SHA256SUMS", "release.json" in paths)

lin = stage("linux", platform="linux", arch="x86_64")
lrel = json.load(open(os.path.join(lin["out"], "release.json")))
C.check("linux: no lima tree", sorted(os.listdir(lin["out"])), ["SHA256SUMS", "python", "release.json", "wellforge"])
C.check("linux: lima_version null and no limactl executable", (lrel["lima_version"], "lima/bin/limactl" in lrel["executables"]), (None, False))
C.true("linux digest differs from darwin", lin["digest"] != r1["digest"])
C.raises("unsupported platform", "unsupported_platform", lambda: stage("bsd", platform="freebsd"))

# tamper: a changed bundle file no longer matches SHA256SUMS; a changed committed source changes the digest
victim = os.path.join(b1, "wellforge", "forgenode", "__init__.py")
os.chmod(victim, 0o644)
with open(victim, "ab") as fh:
    fh.write(b"# tampered\n")
C.true("tamper: a changed bundle file changes the computed SHA256SUMS", B.sums_text(b1) != open(os.path.join(b1, "SHA256SUMS"), "rb").read())
write("wellforge-plugin/scripts/forgenode/__init__.py", b"# changed\n")
git("commit", "-q", "-am", "change")
r3 = stage("three")
C.true("tamper: a changed source gives a different digest", r3["digest"] != r1["digest"])
write("wellforge-plugin/scripts/unrelated.py", b"# changed, not staged\n")
git("commit", "-q", "-am", "unrelated")
C.check("a change outside the staged sources keeps the content digest except the commit",
        json.load(open(os.path.join(stage("four")["out"], "release.json")))["wellforge_commit"], git("rev-parse", "HEAD"))

# dirty or untracked sources are refused, and nothing is left behind
before = sorted(os.listdir(OUT))
write("wellforge-plugin/scripts/forgeworker/__init__.py", b"# uncommitted\n")
e = C.raises("dirty tracked source refused", "bundle_unverified", lambda: stage("dirty"))
C.check("the refusal names the file", (e.detail.get("files") if e else None), ["wellforge-plugin/scripts/forgeworker/__init__.py"])
git("checkout", "--", "wellforge-plugin/scripts/forgeworker/__init__.py")
write("wellforge-plugin/scripts/forgenode/new.py", b"# untracked\n")
C.raises("untracked source refused", "bundle_unverified", lambda: stage("untracked"))
os.unlink(os.path.join(FX, "wellforge-plugin/scripts/forgenode/new.py"))
write("wellforge-plugin/.claude-plugin/plugin.json", b'{"name": "wellforge", "version": "9.9.9"}\n')
C.raises("an uncommitted plugin version is refused", "bundle_unverified", lambda: stage("version"))
git("checkout", "--", "wellforge-plugin/.claude-plugin/plugin.json")
write("wellforge-plugin/scripts/elsewhere.txt", b"untracked outside the staged paths\n")
C.true("an untracked file outside the staged paths does not block", stage("outside")["digest"])
os.unlink(os.path.join(FX, "wellforge-plugin/scripts/elsewhere.txt"))
C.check("refusals leave no output and no partial stage", sorted(os.listdir(OUT)), sorted(before + ["outside"]))

C.raises("an existing output directory is refused", "bundle_unverified", lambda: stage("one"))

tampered = tarball(os.path.join(ART, "py-tampered.tar.gz"), [f("python/bin/python3.13", b"other", 0o755)])
C.raises("an artifact that does not match its pin is refused", "artifact_unverified",
         lambda: stage("tampered-art", fetch=lambda a, c: tampered if a.extract_to == "python" else FILES[a.name]))
C.check("an artifact refusal leaves no partial stage", sorted(os.listdir(OUT)), sorted(before + ["outside"]))

os.unlink(os.path.join(FX, "wellforge-plugin/scripts/forge-node.py"))
git("commit", "-q", "-am", "no forge-node yet")
nofn = json.load(open(os.path.join(stage("no-forge-node")["out"], "release.json")))
C.check("forge-node.py is optional until it exists", ("wellforge/forge-node.py" in nofn["executables"],
        "wellforge-plugin/scripts/forge-node.py" in nofn["sources"]), (False, False))
write("wellforge-plugin/scripts/forgerun/migrations.py", b"SCHEMA_VERSION = 2\nSCHEMA_VERSION = 3\n")
git("commit", "-q", "-am", "ambiguous schema")
C.raises("an ambiguous store schema version is refused", "bundle_unverified", lambda: stage("schema"))

# ── 5. the Lima template passes WF-008A check_lima ─────────────────────────────────────────────────
print("# lima template")
tmpl_src = os.path.join(PLUGIN, "config", "node", "lima", "wellforge-node.yaml")
LD = os.path.join(ROOT, "lima-home", "wellforge-node")
os.makedirs(LD)
os.chmod(os.path.join(ROOT, "lima-home"), 0o755)
os.chmod(LD, 0o755)
cfg = os.path.join(LD, "lima.yaml")
shutil.copyfile(tmpl_src, cfg)
os.chmod(cfg, 0o644)
C.check("the Lima template passes check_lima", CL.check_lima(CL.Policy(owners={0, os.geteuid()}, anchor=ROOT), instance_config=cfg), [])
text = open(tmpl_src).read()
code = [ln.split("#", 1)[0].rstrip() for ln in text.splitlines()]
for want in ("vmType: vz", "arch: aarch64", "cpus: 4", 'memory: "6GiB"', 'disk: "20GiB"', "mounts: []",
             "  system: false", "  user: false", "propagateProxyEnv: false",
             '- guestSocket: "/run/user/{{.UID}}/docker.sock"', '  hostSocket: "{{.Dir}}/sock/docker.sock"',
             '  digest: "sha256:50e24e1fb79e89116e939d90aa7738f7af48c442fa1bc2510131e0b39c50348e"'):
    C.true("template line: " + want, want in code)
C.true("template checks Docker's key fingerprint", "DOCKER_KEY_FPR=9DC858229FC7DD38854AE2D88D81803C0EBFCD88" in text)
C.check("every image location is pinned by a digest", text.count("- location:"), text.count("  digest: \"sha256:"))
C.check("the socket is the only forward; the rest are ignore rules",
        (text.count("guestSocket:"), text.count("ignore: true"), text.count("guestIP:")), (1, 4, 4))
for bad in ("hostPort:", "guestPort:", "guestPortRange:", "hostPortRange:"):
    C.true("template has no %s key" % bad, bad not in text)

T.cleanup(ROOT)
C.done()
