#!/usr/bin/env python3
"""forgeworker tarpolicy (WF-008 T10): plan §9.2, §9.3, §6 archive rows, §14 "Archive escapes", AC-6.6, AC-3.6.

The client tar policy in BOTH directions (the handoff GET and the client-built provisioning PUT): only regular files and
directories; no links, devices, FIFOs, setuid/setgid/sticky, `..`, absolute, empty or non-charset names, depth > 3, foreign owner,
oversize or excess entries, duplicates, PAX smuggling, truncated or trailing-data streams; extraction through
`openat(O_NOFOLLOW|O_EXCL)`; the transfers use the exact HEAD-checked mount point. Hostile tars are crafted here byte by byte; the
fake daemon (T4) serves archives from planted volume nodes. Nothing here runs a tar binary or an extractor of the platform.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-tarpolicy.test.py
"""
import io
import json
import os
import struct
import sys
import tarfile
import tempfile
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import tarpolicy as TP  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-tarpolicy")
_wd = threading.Timer(300, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="ft", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
_n = [0]


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


def case(name):
    print("# %s" % name)

    def deco(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        return fn
    return deco


# ── a byte-level tar builder: every field of the header under the test's control ────────────────────────
def _oct(n, width):
    return ("%0*o" % (width - 1, n)).encode() + b"\0"


def header(name, typ=b"0", size=0, mode=0o644, uid=10001, gid=10001, link=b"", prefix=b"", magic=b"ustar\0", base256_size=False):
    h = bytearray(512)
    h[0:len(name)] = name if isinstance(name, bytes) else name.encode()
    h[100:108] = _oct(mode, 8)
    h[108:116] = _oct(uid, 8)
    h[116:124] = _oct(gid, 8)
    h[124:136] = (b"\x80" + struct.pack(">Q", size).rjust(11, b"\0")) if base256_size else _oct(size, 12)
    h[136:148] = _oct(0, 12)
    h[148:156] = b" " * 8
    h[156:157] = typ
    h[157:157 + len(link)] = link
    h[257:263] = magic
    h[263:265] = b"00"
    h[345:345 + len(prefix)] = prefix
    h[148:156] = ("%06o" % sum(h)).encode() + b"\0 "
    return bytes(h)


def pad(data):
    return data + b"\0" * ((-len(data)) % 512)


def tar(*entries, end=True, trailer=b"\0" * 1024):
    """entries: bytes already built (header + pad(data)), or (name, data) / (name, "dir")."""
    out = []
    for e in entries:
        if isinstance(e, bytes):
            out.append(e)
        else:
            name, what = e
            if what == "dir":
                out.append(header(name if name.endswith("/") else name + "/", b"5", mode=0o755))
            else:
                out.append(header(name, size=len(what)) + pad(what))
    return b"".join(out) + (trailer if end else b"")


def pax(records):
    body = b""
    for k, v in records:
        rec = b" %s=%s\n" % (k.encode(), v.encode())
        n = len(rec) + 1
        while len(str(n)) + len(rec) != n:
            n = len(str(n)) + len(rec)
        body += str(n).encode() + rec
    return header("PaxHeader", b"x", size=len(body)) + pad(body)


class Stream:
    """A stream over bytes that can fail at a given offset (a transport failure mid-stream)."""

    def __init__(self, data, fail_at=None):
        self.b, self.fail_at = io.BytesIO(data), fail_at

    def read(self, n=-1):
        if self.fail_at is not None and self.b.tell() + (n if n and n > 0 else 0) > self.fail_at:
            raise D.DockerDisconnected("reset mid-stream", reason="incomplete_body")
        return self.b.read(n)


def reason_of(fn, code="handoff_rejected"):
    try:
        fn()
    except WorkerError as e:
        return (e.code, e.detail.get("reason"))
    except Exception as e:  # noqa: BLE001
        return ("%s: %s" % (type(e).__name__, e), None)
    return ("no error", None)


LIM = TP.HANDOFF_LIMITS


def walked(data, limits=LIM, root="out", code="handoff_rejected"):
    return reason_of(lambda: TP.verify(Stream(data), limits, root=root, code=code))


GOOD = tar(("out", "dir"), ("out/commits.bundle", b"B" * 700), ("out/reports", "dir"), ("out/reports/r.json", b"{}"))

# ═══ A. what is accepted ═══════════════════════════════════════════════════════════════════════════════
@case("A1 a well-formed handoff tar: regular files and directories, owner 10001, relative names below the root")
def _():
    got = TP.verify(Stream(GOOD), LIM, root="out")
    C.check("entries (rel, kind, size)", [(e.rel, e.kind, e.size) for e in got],
            [("", "dir", 0), ("commits.bundle", "file", 700), ("reports", "dir", 0), ("reports/r.json", "file", 2)])


@case("A2 tarfile-written USTAR and PAX tars (what Python and Docker's Go writer emit) are read the same")
def _():
    for fmt in (tarfile.USTAR_FORMAT, tarfile.PAX_FORMAT, tarfile.GNU_FORMAT):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=fmt) as tf:
            for nm, data in (("out", None), ("out/a.txt", b"hello")):
                ti = tarfile.TarInfo(nm)
                ti.uid = ti.gid = 10001
                ti.mtime = 1700000000.5
                if data is None:
                    ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                    tf.addfile(ti)
                else:
                    ti.size, ti.mode = len(data), 0o644
                    tf.addfile(ti, io.BytesIO(data))
        C.check("format %s" % fmt, walked(buf.getvalue()), ("no error", None))


@case("A3 a PAX `path` record carries a long name (only below the depth and charset rules)")
def _():
    long = "out/" + "n" * 150
    got = TP.verify(Stream(tar(pax([("path", long)]), header("short", size=1) + pad(b"x"))), LIM, root="out")
    C.check("long PAX name", [e.rel for e in got], ["n" * 150])


# ═══ B. what is refused, by rule ═══════════════════════════════════════════════════════════════════════
def one(desc, data, want, **kw):
    C.check(desc, walked(data, **kw), want)


@case("B1 links, devices, FIFOs and exotic types are refused by type (both directions)")
def _():
    for typ, why in ((b"2", "symlink"), (b"1", "hardlink"), (b"3", "device"), (b"4", "device"), (b"6", "fifo"), (b"7", "contiguous"),
                     (b"S", "sparse"), (b"L", "gnu_longname"), (b"g", "pax_global"), (b"Z", "type")):
        data = tar(("out", "dir"), header("out/x", typ, link=b"/etc/passwd"))
        one("type %r -> %s" % (typ, why), data, ("handoff_rejected", why))
        one("   same, provisioning direction", tar(header("x", typ, link=b"/etc/passwd")), ("archive_rejected", why), root=None, limits=TP.provision_limits(), code="archive_rejected")


@case("B2 names: `..`, absolute, empty and `.` components, characters outside the set, non-ASCII, outside the root")
def _():
    one("dotdot", tar(("out", "dir"), ("out/../escape", b"x")), ("handoff_rejected", "dotdot"))
    one("dotdot at the end", tar(("out", "dir"), ("out/a/..", b"x")), ("handoff_rejected", "dotdot"))
    one("dot component", tar(("out", "dir"), ("out/./a", b"x")), ("handoff_rejected", "dotdot"))
    one("empty component (//)", tar(("out", "dir"), ("out//a", b"x")), ("handoff_rejected", "dotdot"))
    one("absolute", tar(("out", "dir"), ("/etc/passwd", b"x")), ("handoff_rejected", "absolute"))
    one("a space", tar(("out", "dir"), ("out/a b", b"x")), ("handoff_rejected", "name"))
    one("a backslash", tar(("out", "dir"), ("out/a\\b", b"x")), ("handoff_rejected", "name"))
    one("a colon", tar(("out", "dir"), ("out/a:b", b"x")), ("handoff_rejected", "name"))
    one("non-ASCII", tar(("out", "dir"), header("out/\xe9".encode("latin-1")) + pad(b"")), ("handoff_rejected", "name"))
    one("a file with a trailing slash", tar(("out", "dir"), header("out/a/", b"0")), ("handoff_rejected", "dotdot"))
    one("another root", tar(("elsewhere", "dir"), ("elsewhere/a", b"x")), ("handoff_rejected", "outside_root"))
    one("the root as a file", tar(header("out", b"0", size=1) + pad(b"x")), ("handoff_rejected", "root_not_dir"))
    one("a PAX `..`", tar(pax([("path", "out/../x")]), header("short", size=1) + pad(b"x")), ("handoff_rejected", "dotdot"))
    one("a NUL-smuggled name is cut at the NUL, never extended", tar(("out", "dir"), header(b"out/a\0../../b", size=1) + pad(b"x")),
        ("no error", None))


@case("B3 depth is counted below the root: 3 is the limit")
def _():
    one("a/b/c/d.txt (4) refused", tar(("out", "dir"), ("out/a/b/c/d.txt", b"x")), ("handoff_rejected", "depth"))
    one("a/b/c.txt (3) accepted", tar(("out", "dir"), ("out/a/b/c.txt", b"x")), ("no error", None))


@case("B4 mode and owner: setuid, setgid, sticky, a foreign uid or gid, base-256 numbers")
def _():
    for m in (0o4755, 0o2755, 0o1755):
        one("mode %o" % m, tar(("out", "dir"), header("out/a", mode=m)), ("handoff_rejected", "mode"))
    one("uid 0", tar(("out", "dir"), header("out/a", uid=0)), ("handoff_rejected", "owner"))
    one("gid 0", tar(("out", "dir"), header("out/a", gid=0)), ("handoff_rejected", "owner"))
    one("uid 1000", tar(("out", "dir"), header("out/a", uid=1000)), ("handoff_rejected", "owner"))
    one("a base-256 size", tar(("out", "dir"), header("out/a", size=5, base256_size=True) + pad(b"hello")), ("handoff_rejected", "bad_header"))
    one("a directory with a size", tar(("out", "dir"), header("out/d/", b"5", size=9)), ("handoff_rejected", "dir_size"))


@case("B5 caps: oversize file (by name), total, entry count, duplicates; the declared size is refused before data is read")
def _():
    one("bundle over 8 MiB", tar(("out", "dir"), header("out/commits.bundle", size=8 * 1024 * 1024 + 1)), ("handoff_rejected", "file_size"))
    one("patch over 4 MiB", tar(("out", "dir"), header("out/uncommitted.patch", size=4 * 1024 * 1024 + 1)), ("handoff_rejected", "file_size"))
    one("report over 1 MiB", tar(("out", "dir"), header("out/r.json", size=1024 * 1024 + 1)), ("handoff_rejected", "file_size"))
    small = TP.Limits(max_total=2000, max_entries=3, max_depth=3)
    one("total over the cap", tar(("out", "dir"), ("out/a", b"x" * 1500), ("out/b", b"x" * 600)), ("handoff_rejected", "total_size"), limits=small)
    one("entry flood", tar(*[("out/f%d" % i, b"x") for i in range(5)]), ("handoff_rejected", "entries"), limits=small)
    one("256 entries is the plan cap, 257 is over", tar(*[("out/f%d" % i, b"") for i in range(257)]), ("handoff_rejected", "entries"))
    one("a duplicate name", tar(("out", "dir"), ("out/a", b"x"), ("out/a", b"y")), ("handoff_rejected", "duplicate"))
    one("a duplicate directory", tar(("out", "dir"), ("out/d", "dir"), ("out/d", "dir")), ("handoff_rejected", "duplicate"))


@case("B6 PAX smuggling: xattrs, linkpath, a size or uid override, global headers, a dangling PAX header")
def _():
    one("SCHILY.xattr", tar(("out", "dir"), pax([("SCHILY.xattr.security.capability", "x")]) + header("out/a") + pad(b"")), ("handoff_rejected", "pax_key"))
    one("linkpath", tar(("out", "dir"), pax([("linkpath", "/etc")]) + header("out/a") + pad(b"")), ("handoff_rejected", "pax_key"))
    one("a PAX uid of 0 overrides a clean header", tar(("out", "dir"), pax([("uid", "0")]) + header("out/a") + pad(b"")), ("handoff_rejected", "owner"))
    one("a PAX size beyond the cap overrides a small header", tar(("out", "dir"), pax([("size", str(9 * 1024 * 1024))]) + header("out/commits.bundle")),
        ("handoff_rejected", "file_size"))
    one("a PAX header with no entry after it", tar(("out", "dir"), pax([("path", "out/a")])), ("handoff_rejected", "bad_pax"))
    one("two PAX headers", tar(("out", "dir"), pax([("path", "out/a")]) + pax([("path", "out/b")]) + header("x") + pad(b"")), ("handoff_rejected", "bad_pax"))
    one("a malformed PAX record", tar(("out", "dir"), header("PaxHeader", b"x", size=4) + pad(b"zz=1")), ("handoff_rejected", "bad_pax"))


@case("B7 truncation and trailing data: never a shorter tar")
def _():
    one("ends mid-header", GOOD[:300], ("handoff_rejected", "truncated"))
    one("ends mid-data", tar(("out", "dir"), ("out/a", b"x" * 700), end=False)[:512 + 512 + 100], ("handoff_rejected", "truncated"))
    one("ends after the last entry with no end-of-archive blocks", tar(("out", "dir"), ("out/a", b"x"), end=False), ("handoff_rejected", "truncated"))
    one("one zero block only", tar(("out", "dir"), end=False) + b"\0" * 512, ("handoff_rejected", "truncated"))
    one("non-zero data after the trailer", GOOD + b"X", ("handoff_rejected", "trailing_data"))
    one("zeros after the trailer (a record pad) are fine", GOOD + b"\0" * 8192, ("no error", None))
    one("more than 1 MiB of zeros after the trailer", GOOD + b"\0" * (TP.TRAILER_ZEROS_MAX + 4096), ("handoff_rejected", "trailing_data"))
    one("a bad checksum", GOOD[:148] + b"0000000\0" + GOOD[156:], ("handoff_rejected", "bad_header"))
    one("not a tar at all", b"hello world" * 100, ("handoff_rejected", "bad_header"))
    got = reason_of(lambda: TP.verify(Stream(GOOD, fail_at=700), LIM, root="out"))
    C.check("a transport reset mid-stream", got, ("handoff_rejected", "transport"))


# ═══ C. extraction through openat(O_NOFOLLOW|O_EXCL) ═══════════════════════════════════════════════════
def dest():
    d = os.path.join(ROOT, uniq("dest"))
    os.mkdir(d, 0o700)
    return d, os.open(d, os.O_RDONLY | os.O_DIRECTORY)


def tree(d):
    out = {}
    for dp, dns, fns in os.walk(d):
        for n in dns + fns:
            p = os.path.join(dp, n)
            out[os.path.relpath(p, d)] = ("d" if os.path.isdir(p) and not os.path.islink(p) else "f", T.mode(p))
    return out


@case("C1 extraction writes files 0600 and directories 0700 whatever the tar says, and returns sizes and sha256")
def _():
    d, fd = dest()
    res = TP.extract(Stream(GOOD), fd, LIM, root="out")
    C.check("tree", tree(d), {"commits.bundle": ("f", 0o600), "reports": ("d", 0o700), "reports/r.json": ("f", 0o600)})
    C.check("result", {k: v["size"] for k, v in res.items()}, {"commits.bundle": 700, "reports/r.json": 2})
    import hashlib
    C.check("sha256", res["reports/r.json"]["sha256"], hashlib.sha256(b"{}").hexdigest())
    with open(os.path.join(d, "commits.bundle"), "rb") as f:
        C.check("bytes", f.read(), b"B" * 700)
    os.close(fd)


@case("C2 a violation after earlier entries were written removes them again")
def _():
    d, fd = dest()
    bad = tar(("out", "dir"), ("out/ok", b"fine"), ("out/sub", "dir"), ("out/sub/ok2", b"fine"), header("out/evil", b"2", link=b"/etc/passwd"))
    got = reason_of(lambda: TP.extract(Stream(bad), fd, LIM, root="out"))
    C.check("rejected", got, ("handoff_rejected", "symlink"))
    C.check("nothing left", tree(d), {})
    os.close(fd)


@case("C3 an existing symlink or file in the destination is never followed or overwritten (O_NOFOLLOW|O_EXCL)")
def _():
    d, fd = dest()
    outside = os.path.join(ROOT, uniq("outside"))
    os.mkdir(outside)
    os.symlink(outside, os.path.join(d, "reports"))        # planted directory link
    got = reason_of(lambda: TP.extract(Stream(GOOD), fd, LIM, root="out"))
    C.check("rejected", got, ("handoff_rejected", "path_conflict"))
    C.check("nothing written through the link", os.listdir(outside), [])
    os.close(fd)
    d, fd = dest()
    target = os.path.join(ROOT, uniq("victim"))
    with open(target, "w") as f:
        f.write("keep")
    os.symlink(target, os.path.join(d, "commits.bundle"))   # planted file link
    got = reason_of(lambda: TP.extract(Stream(GOOD), fd, LIM, root="out"))
    C.check("rejected (O_EXCL)", got, ("handoff_rejected", "path_conflict"))
    with open(target) as f:
        C.check("the link target is untouched", f.read(), "keep")
    os.close(fd)


@case("C4 a file entry whose parent is a file is a path conflict, not a crash")
def _():
    d, fd = dest()
    bad = tar(("out", "dir"), ("out/a", b"x"), ("out/a/b", b"y"))
    C.check("rejected", reason_of(lambda: TP.extract(Stream(bad), fd, LIM, root="out")), ("handoff_rejected", "path_conflict"))
    os.close(fd)


# ═══ D. building the provisioning tar (client side) ════════════════════════════════════════════════════
@case("D1 build_tar: regular files, mode 0644, owner 10001:10001, passes its own policy; size cap refuses before a byte is built")
def _():
    body, length = TP.build_tar([("base.bundle", b"B" * 1000), ("base.sha", b"a" * 40 + b"\n"), ("declared.txt", b"depth=1\n")], TP.provision_limits(), tmpdir=ROOT)
    data = body.read()
    C.check("length", length, len(data))
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        C.check("members", sorted((m.name, m.type, m.mode, m.uid, m.gid, m.size) for m in tf.getmembers()),
                sorted([("base.bundle", tarfile.REGTYPE, 0o644, 10001, 10001, 1000), ("base.sha", tarfile.REGTYPE, 0o644, 10001, 10001, 41),
                        ("declared.txt", tarfile.REGTYPE, 0o644, 10001, 10001, 8)]))
    body.close()
    C.check("over the cap", reason_of(lambda: TP.build_tar([("base.bundle", b"B" * 2000)], TP.provision_limits(1000), tmpdir=ROOT)), ("archive_rejected", "too_large"))
    C.check("the plan's 512 MiB is the ceiling whatever the caller asks", TP.provision_limits(10 ** 12).max_total, 512 * 1024 * 1024)
    C.check("a hostile name is refused by the builder's own check", reason_of(lambda: TP.build_tar([("../x", b"1")], TP.provision_limits(), tmpdir=ROOT)),
            ("archive_rejected", "dotdot"))


@case("D2 build_tar reads host files by descriptor with O_NOFOLLOW (a link is never followed)")
def _():
    d = os.path.join(ROOT, uniq("src"))
    os.mkdir(d, 0o700)
    with open(os.path.join(d, "real"), "wb") as f:
        f.write(b"R" * 10)
    os.symlink(os.path.join(d, "real"), os.path.join(d, "link"))
    dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    body, length = TP.build_tar([("base.bundle", (dfd, "real"))], TP.provision_limits(), tmpdir=ROOT)
    body.close()
    try:
        TP.build_tar([("base.bundle", (dfd, "link"))], TP.provision_limits(), tmpdir=ROOT)
        C.check("a link is refused", "no error", "error")
    except OSError:
        C.check("a link is refused", True, True)
    os.close(dfd)


# ═══ E. the transfers against the fake daemon: the HEAD-checked exact mount point ═════════════════════
def newfake():
    f = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
    f.start()
    return f


def client(f, **kw):
    c = T.docker_client(f.path, before_send=lambda i: None, **kw)
    c.negotiate()
    return c


def helper(f, c, binds=("ws:/v",)):
    img = f.add_image()
    for b in binds:
        c.volume_create({"Name": b.split(":")[0]})
    return c.container_create(uniq("h"), {"Image": img, "HostConfig": {"Binds": list(binds)}})["Id"]


def heads_and_puts(f):
    return [(r["method"]) for r in f.seen() if r["method"] in ("HEAD", "PUT")]


@case("E1 upload: HEAD of the exact mount point, then PUT the client-built tar; the files land owner-checked")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("in:/in",))
    n = TP.upload(c, h, "/in", [("base.bundle", b"B" * 600), ("base.sha", b"a" * 40 + b"\n")], tmpdir=ROOT)
    C.check("sequence", heads_and_puts(f), ["HEAD", "PUT"])
    C.check("files in the volume", sorted(k for k, v in f.volumes["in"]["_files"].items() if v["type"] == "file"), ["base.bundle", "base.sha"])
    C.check("returned the tar length", n > 600, True)
    f.stop()


@case("E2 a path that is not the recorded mount point is refused before ANY request (subpath, parent, trailing slash, `..`, relative)")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("in:/in",))
    base = len(f.seen())
    for p in ("/in/sub", "/", "/in/", "/in/../etc", "in", "/in//x", "/in\n", ""):
        C.check("mount point %r" % p, reason_of(lambda: TP.head_checked(c, h, p, recorded=("/in",)), "archive_rejected")[0], "archive_rejected")
    C.check("path != recorded", reason_of(lambda: TP.head_checked(c, h, "/in", "/in/sub"))[0:2], ("archive_rejected", "path_mismatch"))
    C.check("no request was sent", len(f.seen()), base)
    f.stop()


@case("E3 HEAD refuses a mount point that is a link (linkTarget), a file, or a non-directory mode")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("v:/v",))
    f.volumes["v"]["_files"]["lnk"] = {"type": "symlink", "mode": 0o777, "link": "/etc", "data": b""}
    f.volumes["v"]["_files"]["file"] = {"type": "file", "mode": 0o644, "data": b"x"}
    f.volumes["v"]["_files"]["dir"] = {"type": "dir", "mode": 0o755, "data": b""}
    C.check("symlink in the path", reason_of(lambda: TP.head_checked(c, h, "/v/lnk"), "archive_rejected"), ("archive_rejected", "link_target"))
    C.check("a file", reason_of(lambda: TP.head_checked(c, h, "/v/file"), "archive_rejected"), ("archive_rejected", "not_directory"))
    C.check("a directory is accepted", TP.head_checked(c, h, "/v/dir")["name"], "dir")
    C.check("a missing path", reason_of(lambda: TP.head_checked(c, h, "/v/nothing"), "archive_rejected"), ("archive_rejected", "head_failed"))
    f.stop()


@case("E4 upload through a symlink at the mount point never PUTs (nothing escapes through the link)")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("v:/v",))
    f.volumes["v"]["_files"]["lnk"] = {"type": "symlink", "mode": 0o777, "link": "/etc", "data": b""}
    got = reason_of(lambda: TP.upload(c, h, "/v/lnk", [("a", b"x")], tmpdir=ROOT), "archive_rejected")
    C.check("refused", got, ("archive_rejected", "link_target"))
    C.check("no PUT, no escaped write", (heads_and_puts(f), f.escaped_writes), (["HEAD"], []))
    f.stop()


@case("E5 an oversize provisioning tar is refused before ANY request (no HEAD, no PUT)")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("in:/in",))
    base = len(f.seen())
    got = reason_of(lambda: TP.upload(c, h, "/in", [("base.bundle", b"B" * 5000)], limits=TP.provision_limits(1000), tmpdir=ROOT), "archive_rejected")
    C.check("refused", got, ("archive_rejected", "too_large"))
    C.check("no request", len(f.seen()), base)
    f.stop()


@case("E6 a failed PUT is reported as PARTIAL (the volume must be discarded), the guard sees the journaled operation")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("in:/in",))
    f.script("PUT", r"/containers/.*/archive", FD.status(500, {"message": "invalid entry"}), times=1)
    seen = []

    def guard(op, fn, meta=None):
        seen.append((op, meta))
        return fn(None)
    try:
        TP.upload(c, h, "/in", [("a", b"x")], guard=guard, tmpdir=ROOT)
        C.check("raised", "no error", "archive_rejected")
    except WorkerError as e:
        C.check("code, partial", (e.code, e.detail.get("reason"), e.detail.get("partial")), ("archive_rejected", "put_failed", True))
    C.check("the PUT went through the guard", seen, [("archive.put", {"object_id": h})])
    f.stop()


@case("E7 download: HEAD, GET from the exited helper, extract through the policy (hostile entries -> handoff_rejected, nothing left)")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("out:/out",))
    files = f.volumes["out"]["_files"]
    files["commits.bundle"] = {"type": "file", "mode": 0o644, "data": b"B" * 100}
    files["reports"] = {"type": "dir", "mode": 0o755, "data": b""}
    files["reports/r.json"] = {"type": "file", "mode": 0o644, "data": b"{}"}
    d, fd = dest()
    # the fake's tar entries carry uid 0: the policy demands 10001, so a faithful (uid 10001) archive is scripted instead
    good = tar(("out", "dir"), ("out/commits.bundle", b"B" * 100), ("out/reports", "dir"), ("out/reports/r.json", b"{}"))
    f.script("GET", r"/containers/.*/archive", FD.raw(
        b"HTTP/1.1 200 OK\r\nContent-Type: application/x-tar\r\nX-Docker-Container-Path-Stat: "
        + __import__("base64").b64encode(json.dumps({"name": "out", "size": 0, "mode": TP.MODE_DIR | 0o755, "linkTarget": ""}).encode())
        + b"\r\nContent-Length: " + str(len(good)).encode() + b"\r\nConnection: close\r\n\r\n" + good), times=1)
    res = TP.download(c, h, "/out", fd)
    C.check("files", sorted(res), ["commits.bundle", "reports/r.json"])
    C.check("HEAD before GET", [r["method"] for r in f.seen() if r["method"] in ("HEAD", "GET") and "archive" in r["path"]], ["HEAD", "GET"])
    os.close(fd)
    # the daemon's own tar (uid 0 entries) is refused by the owner rule
    d, fd = dest()
    got = reason_of(lambda: TP.download(c, h, "/out", fd))
    C.check("foreign owner refused", got, ("handoff_rejected", "owner"))
    C.check("nothing left behind", tree(d), {})
    os.close(fd)
    f.stop()


@case("E8 download: a path that is not the mount point, a link at the mount point, a failed GET -> rejected, nothing extracted")
def _():
    f = newfake()
    c = client(f)
    h = helper(f, c, ("v:/v",))
    f.volumes["v"]["_files"]["lnk"] = {"type": "symlink", "mode": 0o777, "link": "/etc", "data": b""}
    d, fd = dest()
    C.check("link at the mount point", reason_of(lambda: TP.download(c, h, "/v/lnk", fd), "archive_rejected"), ("archive_rejected", "link_target"))
    C.check("relative mount point", reason_of(lambda: TP.download(c, h, "v", fd), "archive_rejected")[0], "archive_rejected")
    f.script("GET", r"/containers/.*/archive", FD.status(500, {"message": "boom"}), times=1)
    C.check("a failed GET", reason_of(lambda: TP.download(c, h, "/v", fd)), ("handoff_rejected", "get_failed"))
    C.check("nothing extracted", tree(d), {})
    os.close(fd)
    f.stop()


C.done()
