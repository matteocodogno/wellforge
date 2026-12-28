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
HP = "adapters/runtime/%s/" % B.HARNESS_PACKAGE   # the harness package's directory (repository layout)
HPB = B.ADAPTERS_AT + HP                          # ... and in a bundle or release
from forgenode import manifest as M  # noqa: E402
from forgenode.layout import RELEASE_SCHEMA  # noqa: E402
from forgeworker import closure as CL  # noqa: E402

C = T.Checker("forgenode-bundle")
ROOT = T.make_tmp()
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
PLUGIN = os.path.join(REPO, "wellforge-plugin")


def _refuses(fn):
    try:
        fn()
    except ValueError:
        return True
    return False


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

# WF-008C G-C: fetch_pinned, the sha256-only pin of the gate-runtime PyYAML wheel (same cache and refusals)
WN = "pyyaml-6.0.4-cp312-cp312-x.whl"
WU = "https://files.pythonhosted.org/packages/af/fb/d5/" + WN
WP = b"wheel bytes" * 50
WH = hashlib.sha256(WP).hexdigest()
wc = os.path.join(ROOT, "wcache")
C.check("fetch_pinned returns the verified file", sha(M.fetch_pinned(WN, WU, WH, wc, urlopen=opener(WP))), WH)
C.raises("fetch_pinned: sha256 mismatch refused", "artifact_unverified",
         lambda: M.fetch_pinned(WN, WU, "0" * 64, wc, urlopen=opener(WP)))
C.check("fetch_pinned: a mismatch leaves no partial download", [n for n in os.listdir(wc) if n.endswith(".part")], [])
C.raises("fetch_pinned: a download over the bound is refused", "artifact_unverified",
         lambda: M.fetch_pinned(WN, WU, WH, os.path.join(ROOT, "wcache2"), limit=len(WP) - 1, urlopen=opener(WP)))
for desc, url in [("the GitHub host (not the wheel host)", "https://github.com/o/r/releases/download/v1/" + WN),
                  ("plain http", "http://files.pythonhosted.org/packages/" + WN),
                  ("a url naming another file", "https://files.pythonhosted.org/packages/other.whl")]:
    C.raises("fetch_pinned refuses " + desc, "artifact_unverified", lambda u=url: M.fetch_pinned(WN, u, WH, wc, urlopen=opener(WP)))
C.raises("fetch_pinned: a final URL off the wheel host is refused", "artifact_unverified",
         lambda: M.fetch_pinned(WN, WU, WH, os.path.join(ROOT, "wcache3"), urlopen=opener(WP, "https://github.com/x/" + WN)))
C.check("the artifact allowlist does not admit the wheel host", M.check_url(WU), False)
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
# WF-008C G-C: stand-ins for every runtime source (the real tree is staged by forgenode-bundle-runtime.test.py)
for _src, _dst, _req in B.SOURCES:
    if _req and not os.path.exists(os.path.join(FX, _src)):
        write(_src + ("/__init__.py" if "." not in os.path.basename(_src) else ""), b"# runtime stand-in\n")
for _rel in ("scripts/forgesched/request.py", "scripts/forgesched/supervisor.py", "scripts/forgesched/wsinit.py",
             "config/risk-policy.yml", "config/workflows/catalogue.json", "config/workflows/plan-0.1.schema.json",
             "config/workflows/compiled/mvp.plan.json", "config/workflows/compiled/production.plan.json",
             "config/workflows/compiled/native/mvp.plan.json", "config/workflows/compiled/native/production.plan.json"):
    write("wellforge-plugin/" + _rel, b"# runtime stand-in\n")
write(B.ADAPTER_DECLARATION, json.dumps({"kind": "execution", "test_double": False, "implementation": {
    "kind": "module", "path": HP + "exec_mod/adapter.py"}}).encode())
for _f in B.ADAPTER_PACKAGE_FILES + ("exec_mod/__init__.py", "exec_mod/adapter.py", "fake/double.py"):
    write(HP + _f, b"# adapter stand-in\n")
# WF-008C G-C: a synthetic PyYAML wheel - the package's modules, plus what must never be extracted: the C extension,
# the `_yaml` shim package, a data file, a subpackage and the dist-info
import zipfile  # noqa: E402
WHL_NAME = "pyyaml-6.0.4-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64.whl"


def make_wheel(path, members):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return path


WHL_MEMBERS = [("yaml/%s.py" % m, ("# yaml.%s\n" % m).encode()) for m in B.YAML_MODULES] + [
    ("yaml/_yaml.cpython-312-aarch64-linux-gnu.so", b"\x7fELF"), ("_yaml/__init__.py", b"# shim\n"),
    ("yaml/data.txt", b"x"), ("yaml/sub/mod.py", b"# sub\n"), ("PyYAML-6.0.4.dist-info/RECORD", b"r")]
WHL = make_wheel(os.path.join(ART, WHL_NAME), WHL_MEMBERS)
WHL_PIN = {"name": WHL_NAME, "url": "https://files.pythonhosted.org/packages/af/fb/x/" + WHL_NAME, "sha256": sha(WHL)}
write("wellforge-plugin/config/gate-runtime.json",
      json.dumps({"schema": 1, "pyyaml_wheel": WHL_PIN,
                  "files": [".claude-plugin/plugin.json", "config/gate-runtime.json", "config/risk-policy.yml",
                            "config/workflows/catalogue.json", "scripts/forge-state.py"]}).encode())
git("add", "-A")
git("commit", "-q", "-m", "fixture")
HEAD = git("rev-parse", "HEAD")


def fake_fetch(artifact, cache_dir):
    return FILES[artifact.name]


OUT = os.path.join(ROOT, "out")
os.mkdir(OUT)


def fake_wheel(name, url, sha256, cache_dir):
    return WHL


def stage(name, platform="darwin", arch="arm64", fetch=fake_fetch, fetch_wheel=fake_wheel):
    return B.stage(os.path.join(OUT, name), platform=platform, arch=arch, repo_root=FX,
                   cache_dir=os.path.join(ROOT, "stage-cache"), fetch=fetch, fetch_wheel=fetch_wheel)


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
C.check("layout: top level (G-C: the plugin-root files sit beside wellforge/, the adapter inside it)", sorted(os.listdir(b1)),
        [".claude-plugin", "SHA256SUMS", "config", "lima", "python", "release.json", "scripts", "wellforge"])
C.check("python3 symlink became a copy of python3.13", open(os.path.join(b1, "python/bin/python3"), "rb").read(),
        b"\x7fELF fake interpreter")
C.check("lima's directory symlink became a directory", kinds.get("lima/share/doc/lima/templates/default.yaml"), "file")
C.check("no __pycache__, .pyc, .pth or pyvenv.cfg", [k for k in kinds if B.excluded(k)], [])
C.check("sources staged under wellforge/ (the adapter trees: below)", sorted(k for k, v in kinds.items() if k.startswith("wellforge/")
        and not k.startswith(B.ADAPTERS_AT + "adapters/") and v == "file"), sorted([
    "wellforge/config/node/artifacts.json", "wellforge/config/node/lima/wellforge-node.yaml",
    "wellforge/egress-image/definition.json", "wellforge/forge-node.py", "wellforge/forge-run.py", "wellforge/forge-sched.py",
    "wellforge/forge-state.py", "wellforge/forge-worker.py",
    "wellforge/forgenode/__init__.py", "wellforge/forgerun/__init__.py", "wellforge/forgerun/migrations.py",
    "wellforge/forgesched/__init__.py", "wellforge/forgesched/request.py", "wellforge/forgesched/supervisor.py",
    "wellforge/forgesched/wsinit.py", "wellforge/forgeworker/__init__.py", "wellforge/native-gate.py",
    "wellforge/run-report.py", "wellforge/schema_subset.py", "wellforge/security-triggers.py",
    "wellforge/worker-image-claude/Dockerfile", "wellforge/worker-image-claude/definition.json", "wellforge/worker-image-gate/definition.json",
    "wellforge/worker-image/definition.json", "wellforge/workflow.py"]
    + ["%s/%s.py" % (B.YAML_DIR, m) for m in B.YAML_MODULES]))
C.check("G-C: the gate-runtime closure at its plugin-relative paths, selected by the pin's own patterns",
        sorted(k for k, v in kinds.items() if v == "file" and k.startswith((".claude-plugin/", "scripts/", "config/"))
               and not (k.startswith("config/workflows/") and k != "config/workflows/catalogue.json")),
        [".claude-plugin/plugin.json", "config/gate-runtime.json", "config/risk-policy.yml", "config/workflows/catalogue.json",
         "scripts/forge-state.py"])
C.check("G-C: the adapter package's binding and the declared module's directory, never a sibling test double",
        sorted(k for k, v in kinds.items() if v == "file" and "adapters/runtime/" in k),
        sorted([HPB + f for f in B.ADAPTER_PACKAGE_FILES]
               + [HPB + "exec_mod/__init__.py", HPB + "exec_mod/adapter.py"]))
C.check("G-C: the adapter's contract ships beside it, under the scripts dir (contract.py's ROOT is wellforge/)",
        sorted(k for k, v in kinds.items() if v == "file" and "adapters/contract/" in k),
        sorted(B.ADAPTERS_AT + s for s, _d, _r in B.SOURCES if s.startswith("adapters/contract/")))
for desc, decl in [("a test double", {"kind": "execution", "test_double": True, "implementation": {"kind": "module", "path": (HP + "m/a.py")}}),
                   ("a module outside adapters/runtime", {"kind": "execution", "test_double": False, "implementation": {"kind": "module", "path": "wellforge-plugin/x/m/a.py"}}),
                   ("a module not in a package subdirectory", {"kind": "execution", "test_double": False, "implementation": {"kind": "module", "path": (HP + "a.py")}}),
                   ("a traversal", {"kind": "execution", "test_double": False, "implementation": {"kind": "module", "path": "adapters/runtime/../m/x/a.py"}}),
                   ("a prompt declaration", {"kind": "prompt", "test_double": False, "implementation": {"kind": "module", "path": (HP + "m/a.py")}}),
                   ("a module in the fake package, even undeclared as a double", {"kind": "execution", "test_double": False, "implementation": {"kind": "module", "path": (HP + "fake/exec_adapter.py")}}),
                   ("a module in the conformance suites", {"kind": "execution", "test_double": False, "implementation": {"kind": "module", "path": (HP + "conformance/runtime_suite.py")}}),
                   ("a module of another package", {"kind": "execution", "test_double": False, "implementation": {"kind": "module", "path": "adapters/runtime/other_pkg/m/a.py"}})]:
    C.true("G-C: adapter_layout refuses " + desc, _refuses(lambda d=decl: B.adapter_layout(json.dumps(d).encode())))
C.check("G-C: wellforge/yaml/ is exactly the wheel's yaml/*.py (no C extension, _yaml shim, data, subpackage or dist-info)",
        sorted(k for k in kinds if k.startswith(B.YAML_DIR + "/")), sorted("%s/%s.py" % (B.YAML_DIR, m) for m in B.YAML_MODULES))
C.check("G-C: the extracted modules are the wheel's bytes", open(os.path.join(b1, B.YAML_DIR, "nodes.py"), "rb").read(), b"# yaml.nodes\n")
C.check("G-C: release.json records the wheel, as config/gate-runtime.json pins it",
        json.load(open(os.path.join(b1, "release.json")))["pyyaml_wheel"], dict(WHL_PIN, extracted_to=B.YAML_DIR))
C.check("G-C: the harness's fake/ beside the declared module is never staged", [k for k in kinds if "/fake/" in k], [])
C.check("G-C: runtime_forbidden flags the test doubles and conformance suites, nothing else",
        B.runtime_forbidden([HPB + "fake/adapter.py", HPB + "conformance/report.py", HPB + "claude_code/adapter.py",
                             HPB + "contract.py", "wellforge/forgesched/fake.py", HP + "fake/x.py", HPB + "fake.py"]),
        [HP + "fake/x.py", HPB + "conformance/report.py", HPB + "fake/adapter.py"])
C.check("G-C: the closure copy and the scripts-dir copy of a script are the same bytes",
        open(os.path.join(b1, "scripts/forge-state.py"), "rb").read(), open(os.path.join(b1, "wellforge/forge-state.py"), "rb").read())
C.check("G-C: nothing of the runtime inventory is missing", B.runtime_missing(
    [k for k, v in kinds.items() if v == "file"], lambda: open(os.path.join(b1, B.GATE_PINS), "rb").read()), [])
C.check("WF-008C I4: the history verifier's definition is optional until it lands (not staged while absent)",
        "wellforge/history-verifier-image/definition.json" in kinds, False)

rel = json.load(open(os.path.join(b1, "release.json")))
C.check("release.json keys (plan §3)", sorted(rel), sorted([
    "schema", "wellforge_version", "wellforge_commit", "platform", "arch", "artifacts", "sources", "executables",
    "python_version", "lima_version", "store_schema_version", "pyyaml_wheel"]))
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
C.check("linux: no lima tree", sorted(os.listdir(lin["out"])),
        [".claude-plugin", "SHA256SUMS", "config", "python", "release.json", "scripts", "wellforge"])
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
# WF-008C G-C: a missing runtime source, or a closure pattern that selects nothing, refuses the stage
git("rm", "-q", "wellforge-plugin/config/workflows/plan-0.1.schema.json")
git("commit", "-q", "-m", "no plan schema")
e = C.raises("G-C: a missing plan schema refuses the stage", "bundle_unverified", lambda: stage("no-plan"))
C.check("G-C: the refusal names it", (e.detail.get("missing") if e else None), ["config/workflows/plan-0.1.schema.json"])
git("revert", "--no-edit", "HEAD")
git("rm", "-q", "wellforge-plugin/scripts/schema_subset.py")
git("commit", "-q", "-m", "no schema_subset")
e = C.raises("G-C: a missing required script refuses the stage", "bundle_unverified", lambda: stage("no-subset"))
C.true("G-C: the refusal names the source", e is not None and "schema_subset.py" in e.message)
git("revert", "--no-edit", "HEAD")
write("wellforge-plugin/config/gate-runtime.json", json.dumps({"schema": 1, "files": ["config/nothing/*.yml"]}).encode())
git("commit", "-q", "-am", "a pattern that selects nothing")
e = C.raises("G-C: a gate-runtime pattern selecting no tracked file refuses the stage", "bundle_unverified", lambda: stage("no-closure"))
C.true("G-C: the refusal names the pattern", e is not None and "config/nothing/*.yml" in e.message)
git("revert", "--no-edit", "HEAD")
C.check("G-C: refusals leave no partial stage", [n for n in os.listdir(OUT) if n.startswith(".stage-") or n in ("no-plan", "no-subset", "no-closure")], [])
for pat, path, want in [("config/gates/**", "config/gates/a/b.yml", True), ("config/gates/**", "config/gates/x", True),
                        ("config/gates/**", "config/gates/.hidden", False), ("config/workflows/native/*.json",
                        "config/workflows/native/mvp.json", True), ("config/workflows/native/*.json",
                        "config/workflows/native/x/mvp.json", False), (".claude-plugin/plugin.json", ".claude-plugin/plugin.json", True),
                        ("scripts/*.py", "scripts/.x.py", False), ("config/*.yml", "config/a.yaml", False)]:
    C.check("glob_match(%r, %r) as glob.glob" % (pat, path), B.glob_match(pat, path), want)
# WF-008C G-C: the PyYAML wheel is verified against the gate-runtime pin and only its pure-Python package is taken
C.raises("G-C: a wheel that does not match the gate-runtime pin refuses the stage", "artifact_unverified",
         lambda: stage("bad-wheel", fetch_wheel=lambda *a: make_wheel(os.path.join(ART, "other.whl"), WHL_MEMBERS[:3])))
for desc, members in [("a wheel without yaml/__init__.py", WHL_MEMBERS[1:]),
                      ("a wheel naming a module twice", WHL_MEMBERS + [WHL_MEMBERS[0]])]:
    wpath = os.path.join(ART, "w-%d.whl" % len(members))
    if os.path.exists(wpath):
        os.unlink(wpath)
    import warnings  # noqa: E402
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")          # zipfile warns on the duplicate name it is asked to write
        make_wheel(wpath, members)
    C.raises("G-C: extraction refuses " + desc, "artifact_unverified",
             lambda w=wpath: M.extract_wheel_package(w, os.path.join(ROOT, "x-" + os.path.basename(w)), "yaml"))
lwhl = os.path.join(ART, "link.whl")
with zipfile.ZipFile(lwhl, "w") as zf:
    zf.writestr("yaml/__init__.py", b"#")
    zi = zipfile.ZipInfo("yaml/evil.py")
    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
    zf.writestr(zi, "/etc/passwd")
C.raises("G-C: extraction refuses a symlink member", "artifact_unverified",
         lambda: M.extract_wheel_package(lwhl, os.path.join(ROOT, "x-link"), "yaml"))
C.raises("G-C: extraction refuses a package over the bound", "artifact_unverified",
         lambda: M.extract_wheel_package(WHL, os.path.join(ROOT, "x-big"), "yaml", limit=40))
C.raises("G-C: extraction refuses a file that is not a zip", "artifact_unverified",
         lambda: M.extract_wheel_package(py_tgz, os.path.join(ROOT, "x-tgz"), "yaml"))
_g = json.load(open(os.path.join(FX, "wellforge-plugin/config/gate-runtime.json")))
write("wellforge-plugin/config/gate-runtime.json", json.dumps({k: v for k, v in _g.items() if k != "pyyaml_wheel"}).encode())
git("commit", "-q", "-am", "no wheel pin")
C.raises("G-C: a gate-runtime pin without pyyaml_wheel refuses the stage", "bundle_unverified", lambda: stage("no-wheel-pin"))
git("revert", "--no-edit", "HEAD")
write(B.ADAPTER_DECLARATION, json.dumps({"kind": "execution", "test_double": False, "implementation": {
    "kind": "module", "path": HP + "fake/adapter.py"}}).encode())
write(HP + "fake/adapter.py", b"# double\n")
git("add", "-A")
git("commit", "-q", "-m", "a declaration pointing at the fake")
e = C.raises("G-C: a declaration whose module is in the fake package refuses the stage", "bundle_unverified",
             lambda: stage("fake-decl"))
C.true("G-C: ... naming the declaration", e is not None and e.detail.get("path") == B.ADAPTER_DECLARATION)
git("revert", "--no-edit", "HEAD")
C.check("G-C: wheel and declaration refusals leave no partial stage",
        [n for n in os.listdir(OUT) if n.startswith(".stage-") or n in ("bad-wheel", "no-wheel-pin", "fake-decl")], [])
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

# ── 6. WF-008C G-C: the REAL tree, staged, runs from the bundle alone ──────────────────────────────
# The expectation is derived from the code, not from a list: the staged release is exercised the way the installed node
# runs it (an isolated interpreter, -I -S -B like the service, nothing of the repository on sys.path, cwd elsewhere): every
# control-plane module imported, submit's assessment inputs, every compiled plan through the store's validator, the
# supervisor's gate-runtime digest and policy version, the scripts it runs by path, and the claude-code execution adapter
# with its declaration. An audit hook records every file opened; any that is outside the release fails, and so does any
# read that fails. The negative control runs the same probe against the release the dda62c7 SOURCES produced.
print("# runtime completeness (G-C)")
RX = os.path.join(ROOT, "real-repo")
os.makedirs(RX)
listed = subprocess.run(["git", "-C", REPO, "ls-files", "-z", "--", "wellforge-plugin", "adapters"], check=True,
                        stdout=subprocess.PIPE).stdout.split(b"\0")
for relb in listed:
    rel_ = relb.decode()
    srcp = os.path.join(REPO, rel_)
    if not rel_ or not os.path.isfile(srcp) or os.path.islink(srcp) or B.excluded(rel_):
        continue
    dstp = os.path.join(RX, rel_)
    os.makedirs(os.path.dirname(dstp), exist_ok=True)
    shutil.copyfile(srcp, dstp)
    os.chmod(dstp, 0o755 if os.stat(srcp).st_mode & 0o111 else 0o644)
with open(os.path.join(RX, B.MANIFEST), "w") as fh:          # the synthetic interpreter pins: nothing is downloaded
    json.dump(manifest_doc, fh)
# The PyYAML wheel: the pinned one when WF_PYYAML_WHEEL names a local copy (verified against the pin, never downloaded
# here); otherwise a stand-in wheel of this interpreter's own pure-Python yaml/ (the RX copy's pin then names its sha256;
# the real pin's fetch and extraction are covered by the fixture sections and a manual run with the pinned wheel).
RPIN = json.load(open(os.path.join(RX, B.GATE_RUNTIME)))["pyyaml_wheel"]
WHEEL = os.environ.get("WF_PYYAML_WHEEL")
if WHEEL:
    M.verify_pinned(WHEEL, RPIN["name"], RPIN["sha256"])
    print("  (the pinned PyYAML wheel, sha256 verified)")
else:
    try:
        import yaml as _host_yaml
    except ImportError:
        _host_yaml = None
    if _host_yaml is not None:
        import zipfile
        WHEEL = os.path.join(ROOT, "standin-" + RPIN["name"])
        ydir = os.path.dirname(_host_yaml.__file__)
        with zipfile.ZipFile(WHEEL, "w") as zf:
            for fn_ in sorted(os.listdir(ydir)):
                if fn_.endswith(".py"):
                    zf.write(os.path.join(ydir, fn_), "yaml/" + fn_)
        gpath = os.path.join(RX, B.GATE_RUNTIME)
        graw = open(gpath).read()
        with open(gpath, "w") as fh:
            fh.write(graw.replace(RPIN["sha256"], sha(WHEEL)))
        print("  (a stand-in wheel of this interpreter's PyYAML %s; set WF_PYYAML_WHEEL for the pinned one)" % _host_yaml.__version__)


def rgit(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "-C", RX, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    "-c", "core.hooksPath=/dev/null"] + list(args), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


if WHEEL is None:
    print("  SKIPPED: the real-tree runtime probe - no PyYAML wheel (set WF_PYYAML_WHEEL, or run with pyyaml importable): "
          "not a verification")
    T.cleanup(ROOT)
    C.done()
    sys.exit()
rgit("init", "-q")
rgit("add", "-A")
rgit("commit", "-q", "-m", "the working tree")
real = B.stage(os.path.join(OUT, "real"), platform="linux", arch="x86_64", repo_root=RX,
               cache_dir=os.path.join(ROOT, "stage-cache"), fetch=fake_fetch, fetch_wheel=lambda n, u, h, c: WHEEL)["out"]
C.check("G-C: wellforge/yaml/ holds exactly PyYAML's pure-Python modules", sorted(
    r for r in os.listdir(os.path.join(real, B.YAML_DIR))), sorted(m + ".py" for m in B.YAML_MODULES))
C.check("G-C: no harness test double or conformance suite is staged", B.runtime_forbidden(
    [ln.split("  ./", 1)[1] for ln in open(os.path.join(real, "SHA256SUMS")).read().splitlines()]), [])
C.check("G-C: release.json records the wheel it extracted, from the gate-runtime pin",
        json.load(open(os.path.join(real, "release.json")))["pyyaml_wheel"],
        {"name": RPIN["name"], "url": RPIN["url"], "sha256": sha(WHEEL), "extracted_to": B.YAML_DIR})
real_sums = [ln.split("  ./", 1)[1] for ln in open(os.path.join(real, "SHA256SUMS")).read().splitlines()]
C.check("G-C: no __pycache__ or bytecode in the real bundle, the adapter trees included",
        [r for r in real_sums if B.excluded(r) or "__pycache__" in r.split("/") or r.endswith(".pyc")], [])
C.true("G-C: the image definitions forgenode/wiring.py reads sit under wellforge/", {
    "wellforge/%s/definition.json" % d for d in ("worker-image-gate", "history-verifier-image", "worker-image-claude",
                                                 "egress-image")} <= set(real_sums))
C.check("G-C: the real bundle carries the whole runtime inventory", B.runtime_missing(
    real_sums, lambda: open(os.path.join(real, B.GATE_PINS), "rb").read(),
    lambda: open(os.path.join(real, B.ADAPTER_DECLARATION_AT), "rb").read()), [])
sys.path.insert(0, os.path.join(RX, "wellforge-plugin", "scripts"))
from forgesched import gateruntime as GR  # noqa: E402
C.check("G-C: the release root's gate-runtime digest is the plugin's (what the pinned image carries)",
        GR.digest(real), GR.digest(os.path.join(RX, "wellforge-plugin")))
sys.path.pop(0)

PROBE = r"""
import importlib, importlib.util, json, os, sys, types
R = sys.argv[1]
opened, errors, notes = set(), [], []
def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes)):
        p = os.fsdecode(args[0])
        opened.add(os.path.normpath(p if os.path.isabs(p) else os.path.join(os.getcwd(), p)))
sys.addaudithook(hook)
def step(name, fn):
    try:
        out = fn()
        if out is False or (isinstance(out, str) and out.startswith("!")):
            errors.append("%s: %s" % (name, out))
    except BaseException as e:
        errors.append("%s: %s: %s" % (name, type(e).__name__, str(e)[:300]))
S = os.path.join(R, "wellforge")
sys.path.insert(0, S)
def imports():
    bad = []
    for pkg in ("forgerun", "forgeworker", "forgesched", "forgenode"):
        for dp, dns, fns in os.walk(os.path.join(S, pkg)):
            dns[:] = sorted(d for d in dns if d not in ("__pycache__", "helpers"))   # helpers/ are scripts run by path
            for fn in sorted(fns):
                if fn.endswith(".py") and fn not in ("probe_script.py",):   # run by path in a container, never imported
                    mod = os.path.relpath(os.path.join(dp, fn), S)[:-3].replace(os.sep, ".")
                    mod = mod[:-9] if mod.endswith(".__init__") else mod
                    try:
                        importlib.import_module(mod)
                    except BaseException as e:
                        bad.append("%s (%s: %s)" % (mod, type(e).__name__, str(e)[:120]))
    return "!" + "; ".join(bad) if bad else True
step("import every control-plane module", imports)
from forgesched import request as RQ, supervisor as SV, recovery as RC, gateruntime as GR, config as SC
from forgerun import store as ST, importer as IM
from forgeworker import run as WR, workspace as WS
from forgeworker.backends import container as CT
step("PLUGIN_DIR is the release root", lambda: RQ.PLUGIN_DIR == R == SV.PLUGIN_DIR or "!%s" % RQ.PLUGIN_DIR)
for pr in RQ.PROFILES:
    for rg in RQ.RIGORS:
        step("compiled plan %s/%s" % (pr, rg), lambda pr=pr, rg=rg: bool(ST.read_plan_snapshot(RQ._plan_path({"profile": pr, "rigor": rg}))[1]))
step("plugin version", lambda: ST.plugin_version() != "unknown")
step("gate-runtime digest", lambda: len(GR.digest(SV.PLUGIN_DIR)) == 64)
step("risk-policy version", lambda: SV.Supervisor._policy_version(types.SimpleNamespace(plugin_dir=SV.PLUGIN_DIR)) is not None)
step("scripts run by path", lambda: all(os.path.isfile(p) for p in (SV.NATIVE_GATE, SV.WSINIT, RC.FORGE_WORKER, WR.SCRIPT,
                                                                   WS.HELPER_PATH, CT.PROBE_PATH, CT.RELAY_PATH)))
step("run-report via the importer", lambda: bool(IM._run_report().ACCEPTED_SCHEMAS))
FS = []
step("forge-state", lambda: FS.append(RQ.forge_state()) or True)
step("the native profile in the catalogue", lambda: bool(FS[0].catalogue_profiles().get(FS[0].NATIVE)))
step("native obligations", lambda: all(FS[0].native_obligations(t, R) is not None for t in RQ.RIGORS))
NG = []
def native_gate():
    sp = importlib.util.spec_from_file_location("probe_native_gate", SV.NATIVE_GATE)
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    m._load_fs()
    NG.append(m)
    return True
step("native-gate.py", native_gate)
def adapter():
    # everything named from the shipped declaration: the plugin never names the harness package itself
    # at the layout forgenode/wiring.py (WF-008C G-A) loads it from: import_dir = <release root S>/adapters/runtime
    decl = json.load(open(os.path.join(S, "adapters", "contract", "declarations", "claude-code.execution.json")))
    path = decl["implementation"]["path"]
    top = path.split("/")[2]
    mod = ".".join(path[len("adapters/runtime/"):-3].split("/"))
    sys.path.insert(0, os.path.join(S, "adapters", "runtime"))
    m = importlib.import_module(mod)
    cls = [c for c in vars(m).values() if isinstance(c, type) and c.__module__ == mod and callable(getattr(c, "declaration", None))]
    ad, contract = SC.load_adapter("claude-code", {
        "import_dir": os.path.join(S, "adapters", "runtime"), "module": mod, "class": cls[0].__name__,
        "contract_module": top + ".execution",
        "settings": {"claude": "/usr/local/bin/claude", "plugin_dir": "/opt/wellforge/plugin",
                     "credential_mode": "api-key-container", "model": "probe-model",
                     "max_turns": {"native-execute": 4, "native-review": 2}, "max_output_tokens": 2048}}, allow_sticky=True)
    d = ad.declaration()
    ct = importlib.import_module(top + ".contract")
    ct.runtime_schema()
    # the contract binding resolves its ROOT to the scripts dir, so its schemas and declarations are the shipped ones
    return (d.harness == "claude-code" and sys.modules[top].__file__.startswith(S + os.sep) and ct.ROOT == S
            and ct.CONTRACT_DIR == os.path.join(S, "adapters", "contract")) or "!" + ct.ROOT
step("claude-code execution adapter", adapter)
def yaml_from_release():
    import yaml
    return yaml.__file__.startswith(os.path.join(S, "yaml") + os.sep) or "!" + yaml.__file__
step("yaml is the release's", yaml_from_release)
step("security triggers", lambda: FS[0]._security_triggers().load_config() is not None)
import subprocess, tempfile
TMP = tempfile.mkdtemp()
os.makedirs(os.path.join(TMP, "specs", "x"))
SPEC = os.path.join(TMP, "specs", "x", "spec.md")
with open(SPEC, "w") as f:
    f.write("---\nstatus: approved\nrigor: mvp\nrisk: low\nprofile: native\nfootprint:\n  - docs/notes.md\n---\n"
            "# x\n\n## Acceptance criteria\n\n- AC-1: a note exists.\n")
def assessment():
    fm, err = FS[0].read_frontmatter(SPEC)
    if err:
        return "!" + err
    a = FS[0].native_assessment(SPEC, fm, TMP, "specs/x")
    ok, why = RQ.native_verdict({"rigor": "mvp"}, "low", fm, a)
    return (a["policy"] is not None and a["footprint_assessed"] and ok) or "!%s %s" % (a, why)
step("submit assessment (frontmatter, risk policy, native verdict)", assessment)
step("native-gate commands", lambda: bool(NG[0].load_commands()))
step("native-gate find_feature", lambda: NG[0].find_feature(TMP, "x")[1] == "specs/x")
def record_review():
    env = {"PATH": "/usr/bin:/bin", "HOME": TMP, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    g = ["git", "-C", TMP, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(g + ["init", "-q"], check=True, env=env)
    subprocess.run(g + ["add", "-A"], check=True, env=env)
    subprocess.run(g + ["commit", "-qm", "x"], check=True, env=env)
    head = subprocess.run(g + ["rev-parse", "HEAD"], check=True, env=env, stdout=subprocess.PIPE).stdout.decode().strip()
    review = os.path.join(TMP, "review.md")
    with open(review, "w") as f:
        f.write("REVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n" % head)
    # the supervisor's own argv (gate_script_argv), with -S: the node's interpreter has no site-packages PyYAML
    argv = SV.gate_script_argv(sys.executable, SV.NATIVE_GATE, "record-review", "--feature", "x", "--file", review,
                               "--context", "probe-review", "--root", ".")
    argv.insert(argv.index("-I") + 1, "-S")
    p = subprocess.run(argv, cwd=TMP, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return p.returncode == 0 or "!rc=%s %s" % (p.returncode, p.stderr.decode()[-300:])
step("native-gate record-review (the supervisor's argv, -I -S)", record_review)
print(json.dumps({"opened": sorted(opened), "errors": errors, "notes": notes, "path": sys.path}))
"""


def probe(release):
    """The probe under the node service's flags: -I -S -B (no site-packages: the host's PyYAML is invisible)."""
    p = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", PROBE, release], cwd=ROOT, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin", "HOME": ROOT, "TMPDIR": ROOT})
    try:
        return json.loads(p.stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"errors": ["probe crashed: %s" % p.stderr.decode()[-800:]], "opened": [], "notes": [], "path": []}


rels = os.path.realpath(real)
node = probe(rels)
C.check("G-C: under the node's flags (-I -S -B) every runtime read is satisfied by the release alone, PyYAML included",
        node["errors"], [])
C.check("G-C: nothing of the repository, and no site-packages, is on the probe's sys.path",
        [x for x in node["path"] if x.startswith((REPO, RX)) or "site-packages" in x], [])
C.check("G-C: no file outside the release is read", [p for p in node["opened"]
        if p.startswith((os.path.realpath(REPO) + os.sep, os.path.realpath(RX) + os.sep))], [])
in_sums = set(real_sums)
C.check("G-C: every release file the probe opened is digested in SHA256SUMS", [p for p in node["opened"]
        if p.startswith(rels + os.sep) and not B.excluded(os.path.relpath(p, rels)) and os.path.relpath(p, rels) not in in_sums], [])
C.true("G-C: the probe really read the release (compiled plans, gate pin, declaration, forge-state, yaml, policies)", all(
    os.path.join(rels, x) in node["opened"] for x in ("config/workflows/compiled/native/production.plan.json", B.GATE_PINS,
                                                      "wellforge/adapters/contract/declarations/claude-code.execution.json",
                                                      "wellforge/forge-state.py", "scripts/native-gate.py",
                                                      "wellforge/yaml/__init__.py", "config/risk-policy.yml",
                                                      "config/security-triggers.yml", "config/verification-commands.yml")))

# negative control 1: the same release without the shipped yaml/ fails every PyYAML read
noyaml = os.path.join(ROOT, "noyaml-release")
shutil.copytree(real, noyaml)
shutil.rmtree(os.path.join(noyaml, B.YAML_DIR))
nyr = probe(os.path.realpath(noyaml))
for want in ("yaml is the release's", "security triggers", "submit assessment", "native-gate commands",
             "native-gate find_feature", "native-gate record-review"):
    C.true("G-C negative control (no wellforge/yaml/): fails " + want, any(e.startswith(want) for e in nyr["errors"]))
C.check("G-C negative control (no wellforge/yaml/): runtime_missing names it",
        "%s/__init__.py" % B.YAML_DIR in B.runtime_missing([r for r in real_sums if not r.startswith(B.YAML_DIR + "/")],
                                                            lambda: b"", lambda: b""), True)

# negative control: the release the dda62c7 SOURCES staged (the same files, minus everything they did not name)
OLD_DSTS = ("wellforge/forge-node.py", "wellforge/forge-worker.py", "wellforge/forge-run.py", "wellforge/forge-sched.py",
            "wellforge/forgenode/", "wellforge/forgeworker/", "wellforge/forgerun/", "wellforge/forgesched/",
            "wellforge/config/node/", "wellforge/worker-image/", "wellforge/worker-image-gate/",
            "wellforge/worker-image-claude/", "wellforge/egress-image/", "wellforge/history-verifier-image/")
old = os.path.join(ROOT, "old-release")
for rel_ in real_sums:
    if rel_.startswith(OLD_DSTS):
        os.makedirs(os.path.dirname(os.path.join(old, rel_)), exist_ok=True)
        shutil.copyfile(os.path.join(real, rel_), os.path.join(old, rel_))
neg = probe(os.path.realpath(old))
C.true("G-C negative control: the dda62c7 release fails the probe (%d failed reads)" % len(neg["errors"]), len(neg["errors"]) >= 5)
for want in ("compiled plan native/production", "forge-state", "gate-runtime digest", "claude-code execution adapter"):
    C.true("G-C negative control names: " + want, any(e.startswith(want) for e in neg["errors"]))
old_missing = B.runtime_missing([r for r in real_sums if r.startswith(OLD_DSTS)], lambda: b"", lambda: b"")
C.true("G-C negative control: runtime_missing names the omissions too (%d)" % len(old_missing),
       {"wellforge/forge-state.py", B.GATE_PINS, B.ADAPTER_DECLARATION_AT, "config/workflows/plan-0.1.schema.json"} <= set(old_missing))

T.cleanup(ROOT)
C.done()
