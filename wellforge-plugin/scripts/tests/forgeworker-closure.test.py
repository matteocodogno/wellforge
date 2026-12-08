#!/usr/bin/env python3
"""forgeworker closure (WF-008 T3): plan §5.3 (the second stage: static Mach-O/ELF inspection, the path rule, planted
writable components), §12 AC-16.1, §14 (Closure row), I5 adversarial column.

Everything is a fixture tree built in a private temp dir; the parsers read deterministic minimal images
(tests/fixtures/forgeworker-closure/build.py, committed as *.bin and regenerated here for equality) and, on the host,
the real interpreter. NO inspected binary is ever executed: an audit-hook spy counts every spawn/exec/dlopen, and a
trap "binary" that would leave a marker if run is among the inspected files.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-closure.test.py
"""
import os
import stat
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

from forgeworker import closure as CL  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

FX = os.path.join(HERE, "fixtures", "forgeworker-closure")
sys.path.insert(0, FX)
import build as B  # noqa: E402

C = T.Checker("forgeworker-closure")
ROOT = T.make_tmp()
_n = [0]


def tree():
    """A fresh private fixture tree (owner-only dirs, 0755 for the ones the closure may read)."""
    _n[0] += 1
    d = os.path.join(ROOT, "t%d" % _n[0])
    os.mkdir(d, 0o755)
    os.chmod(d, 0o755)
    return d


def mkdir(path, mode=0o755):
    os.makedirs(path, exist_ok=True)
    os.chmod(path, mode)
    return path


def put(path, data=b"x", mode=0o755):
    mkdir(os.path.dirname(path))
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, mode)
    return path


def pol(root, **kw):
    return CL.Policy(anchor=root, **kw)


def reasons(findings):
    return sorted({(f["reason"]) for f in findings})


def paths(findings):
    return sorted({f["path"] for f in findings})


# ── 0. fixtures are deterministic and independent tools agree with them ───────────────────────────
print("# fixtures")
gen = tree()
B.write_all(gen)
for name in sorted(B.FIXTURES):
    with open(os.path.join(FX, name), "rb") as a, open(os.path.join(gen, name), "rb") as b:
        C.true("committed %s == regenerated" % name, a.read() == b.read())
if sys.platform == "darwin":
    out = subprocess.run(["otool", "-L", os.path.join(FX, "macho-arm64-rpath.bin")], capture_output=True, text=True).stdout
    C.true("otool (independent parser) reads the fixture's dylibs", "libwf.dylib" in out and "libSystem.B.dylib" in out)

# ── 1. the Mach-O parser ──────────────────────────────────────────────────────────────────────────
print("# Mach-O parser")


def mach(data):
    return CL.parse_macho(CL.Source(data=data))


sl = mach(open(os.path.join(FX, "macho-arm64-rpath.bin"), "rb").read())
C.check("one slice", len(sl), 1)
C.check("dependency kinds and names", sl[0]["deps"], [("load", "/usr/lib/libSystem.B.dylib"), ("load", "@rpath/libwf.dylib"),
                                                      ("weak", "@loader_path/../lib/libweak.dylib")])
C.check("rpaths in order", sl[0]["rpaths"], ["@executable_path/../lib", "@loader_path"])
C.check("install name", sl[0]["id"], "@rpath/libfixture.dylib")
fatsl = mach(open(os.path.join(FX, "macho-fat.bin"), "rb").read())
C.check("fat: both slices parsed", [s["deps"] for s in fatsl],
        [[("load", "/usr/lib/libSystem.B.dylib")], [("load", "@rpath/libx86.dylib")]])
C.check("fat: second slice rpath", fatsl[1]["rpaths"], ["@loader_path/x86"])
wide = mach(B.fat([B.macho(deps=[("load", "/a")]), B.macho(deps=[("load", "/b")])], wide=True))
C.check("fat64 header", [s["deps"] for s in wide], [[("load", "/a")], [("load", "/b")]])
be32 = mach(B.macho(deps=[("reexport", "/usr/lib/libr.dylib"), ("upward", "/usr/lib/libu.dylib"), ("lazy", "/usr/lib/libl.dylib")],
                    big=True, bits64=False))
C.check("big-endian 32-bit: reexport/upward/lazy kinds", [k for k, _ in be32[0]["deps"]], ["reexport", "upward", "lazy"])


def malformed(desc, data, fn=mach):
    C.raises_exc("malformed: " + desc, CL.FormatError, lambda: fn(data))


good = B.macho(deps=[("load", "/usr/lib/libSystem.B.dylib")])
malformed("truncated load commands", good[:-8])
malformed("cmdsize smaller than a command", good[:32] + struct.pack("<II", 0xC, 4) + good[40:])
malformed("cmdsize unaligned", good[:32] + struct.pack("<II", 0xC, 30) + good[40:])
bad_off = bytearray(good)
struct.pack_into("<I", bad_off, 32 + 8, 4096)
malformed("dylib name offset outside its command", bytes(bad_off))
unterminated = bytearray(good)
unterminated[32 + 24:32 + 24 + 4] = b"abcd"
for i in range(32 + 24, len(unterminated)):
    unterminated[i] = 0x61
malformed("name without a NUL terminator", bytes(unterminated))
huge = bytearray(good)
struct.pack_into("<II", huge, 16, 70000, 4 << 20)
malformed("ncmds/sizeofcmds beyond the caps", bytes(huge))
fat_bad = bytearray(B.fat([good]))
struct.pack_into(">I", fat_bad, 16, 1 << 30)
malformed("fat slice offset beyond the file", bytes(fat_bad))
malformed("fat header with 1000 architectures", struct.pack(">II", 0xCAFEBABE, 1000) + b"\0" * 64)
C.check("a script is not an image", CL.inspect_image(put(os.path.join(tree(), "s.sh"), b"#!/bin/sh\necho hi\n"))[0], None)
C.check("a Java class file shares the fat magic but is not an image",
        CL.inspect_image(put(os.path.join(tree(), "A.class"), b"\xca\xfe\xba\xbe\x00\x00\x00\x34" + b"\0" * 64))[0], None)

# ── 2. the ELF parser ─────────────────────────────────────────────────────────────────────────────
print("# ELF parser")


def elfp(data):
    return CL.parse_elf(CL.Source(data=data))


e64 = elfp(open(os.path.join(FX, "elf64-runpath.bin"), "rb").read())
C.check("elf64 needed", e64["needed"], ["libc.so.6", "libwf.so.1"])
C.check("elf64 runpath", e64["runpath"], ["$ORIGIN/../lib"])
C.check("elf64 interp", e64["interp"], "/lib64/ld-linux-x86-64.so.2")
e32 = elfp(open(os.path.join(FX, "elf32-rpath-be.bin"), "rb").read())
C.check("elf32 big-endian needed", e32["needed"], ["libold.so"])
C.check("elf32 rpath split on ':'", e32["rpath"], ["/opt/wf/lib", "$ORIGIN"])
C.check("elf32 class", e32["class"], 32)
C.check("elf with no dynamic section", elfp(B.elf())["needed"], [])
good_elf = B.elf(needed=["libc.so.6"])
malformed("elf truncated inside the dynamic section", good_elf[:-12], elfp)
bad_ph = bytearray(good_elf)
struct.pack_into("<H", bad_ph, 56, 9000)
malformed("elf with 9000 program headers", bytes(bad_ph), elfp)
malformed("not an ELF", b"\x7fELG" + b"\0" * 80, elfp)
no_seg = bytearray(good_elf)
struct.pack_into("<Q", no_seg, 64 + 8, 0x1000)       # first PT_LOAD p_offset ... break the strtab mapping via vaddr
struct.pack_into("<Q", no_seg, 64 + 16, 0x10)
malformed("string table outside every loadable segment", bytes(no_seg), elfp)

# ── 3. the path rule ──────────────────────────────────────────────────────────────────────────────
print("# path rule")
t = tree()
lib = put(os.path.join(t, "a", "b", "f.so"), mode=0o755)
C.check("a clean chain passes", CL.check_path(lib, pol(t)), [])
mkdir(os.path.join(t, "a", "b"), 0o775)
r = CL.check_path(lib, pol(t))
C.check("group-writable parent is refused, naming that directory", (reasons(r), paths(r)),
        (["group_other_writable"], [os.path.join(t, "a", "b")]))
mkdir(os.path.join(t, "a", "b"), 0o755)
os.chmod(lib, 0o757)
C.check("other-writable file is refused", reasons(CL.check_path(lib, pol(t))), ["group_other_writable"])
os.chmod(lib, 0o755)
mkdir(os.path.join(t, "a"), 0o1777)
C.check("a sticky world-writable ancestor is refused (no sticky exemption)",
        reasons(CL.check_path(lib, pol(t))), ["group_other_writable"])
mkdir(os.path.join(t, "a"), 0o755)
C.check("owners excluding the file's owner: refused as `owner`",
        reasons(CL.check_path(lib, CL.Policy(owners={os.geteuid() + 1}, anchor=t))), ["owner"])
C.check("not normalized (..)", reasons(CL.check_path(t + "/a/../a/b/f.so", pol(t))), ["not_normalized"])
C.check("relative path", reasons(CL.check_path("a/b/f.so", pol(t))), ["not_normalized"])
C.check("missing file", reasons(CL.check_path(os.path.join(t, "a", "b", "nope.so"), pol(t))), ["missing"])
C.check("missing is fine for a creatable-check target", CL.check_path(os.path.join(t, "a", "b", "nope.so"), pol(t), must_exist=False), [])
# symlink parent into a writable tree
evil = os.path.join(t, "evil")
put(os.path.join(evil, "libx.dylib"))
mkdir(evil, 0o777)
os.symlink(evil, os.path.join(t, "a", "viaevil"))
r = CL.check_path(os.path.join(t, "a", "viaevil", "libx.dylib"), pol(t))
C.check("a symlinked parent into a writable directory is refused, naming the target", (reasons(r), evil in paths(r)),
        (["group_other_writable"], True))
os.symlink(os.path.join(t, "a", "b"), os.path.join(t, "a", "viagood"))
C.check("a symlinked parent into a clean tree passes", CL.check_path(os.path.join(t, "a", "viagood", "f.so"), pol(t)), [])
os.symlink(os.path.join(evil, "libx.dylib"), os.path.join(t, "a", "leaf.so"))
C.check("a file symlink to a writable tree is refused", "group_other_writable" in reasons(CL.check_path(os.path.join(t, "a", "leaf.so"), pol(t))), True)
os.symlink(os.path.join(t, "a", "loop2"), os.path.join(t, "a", "loop1"))
os.symlink(os.path.join(t, "a", "loop1"), os.path.join(t, "a", "loop2"))
C.check("a symlink loop is refused, not followed forever", reasons(CL.check_path(os.path.join(t, "a", "loop1", "x"), pol(t))), ["symlink_loop"])
C.check("the anchor skips only what is above it",
        reasons(CL.check_path(lib, CL.Policy(owners={0, os.geteuid()}, anchor=os.path.join(t, "a", "b")))), [])
# ACLs
C.check("an ACL (injected probe) is refused", reasons(CL.check_path(lib, pol(t, acl_probe=lambda p: p == lib))), ["acl"])
C.check("an unreadable ACL is refused, not assumed absent",
        reasons(CL.check_path(lib, pol(t, acl_probe=lambda p: (_ for _ in ()).throw(OSError(13, "denied"))))), ["acl_unreadable"])
if sys.platform == "darwin":
    aclf = put(os.path.join(tree(), "acl.so"))
    ok = subprocess.run(["chmod", "+a", "everyone allow read", aclf], capture_output=True).returncode == 0
    C.true("real ACL probe (macOS) sees `chmod +a`", ok and CL.default_acl_probe("darwin")(aclf))
    C.check("real ACL probe (macOS): no ACL on a plain file", CL.default_acl_probe("darwin")(lib), False)
    C.check("real ACL probe flows into the rule", reasons(CL.check_path(aclf, CL.Policy(anchor=os.path.dirname(aclf)))), ["acl"])
elif sys.platform.startswith("linux"):
    C.check("real ACL probe (Linux): no ACL on a plain file", CL.default_acl_probe("linux")(lib), False)

# ── 4. resolution and closure ─────────────────────────────────────────────────────────────────────
print("# resolution")
C.check("@rpath tries each rpath in order",
        CL.macho_candidates("@rpath/l.dylib", "/x/bin/app", "/x/bin/app", ["@executable_path/../lib", "/opt/l", "@loader_path/p"]),
        ["/x/lib/l.dylib", "/opt/l/l.dylib", "/x/bin/p/l.dylib"])
C.check("@loader_path and @executable_path", (CL.macho_candidates("@loader_path/../l.dylib", "/x/lib/a.dylib", "/y/app", []),
                                              CL.macho_candidates("@executable_path/l.dylib", "/x/lib/a.dylib", "/y/app", [])),
        (["/x/l.dylib"], ["/y/l.dylib"]))
C.check("a relative dependency name has no resolution", CL.macho_candidates("libx.dylib", "/a", "/a", []), [None])
C.check("ELF: RUNPATH replaces RPATH, then the default dirs",
        CL.elf_candidates("l.so", "/o/bin/a", {"rpath": ["/r"], "runpath": ["$ORIGIN/../lib"]}, ["/lib"]),
        ["/o/lib/l.so", "/lib/l.so"])
C.check("ELF: RPATH when there is no RUNPATH", CL.elf_candidates("l.so", "/o/a", {"rpath": ["/r"], "runpath": []}, ["/lib"]),
        ["/r/l.so", "/lib/l.so"])
C.check("ELF: $LIB / $PLATFORM are not resolvable (fail closed)",
        CL.elf_candidates("l.so", "/o/a", {"rpath": [], "runpath": ["/x/$LIB"]}, []), [None])
C.check("ELF: a NEEDED with a slash is used as written", CL.elf_candidates("/abs/l.so", "/o/a", {"rpath": [], "runpath": []}, ["/lib"]),
        ["/abs/l.so"])

print("# closure of an image")
t = tree()
exe = put(os.path.join(t, "bin", "app"), B.macho(deps=[("load", "@rpath/libwf.dylib")], rpaths=["@executable_path/../lib", "@executable_path/../lib2"]))
libwf = put(os.path.join(t, "lib2", "libwf.dylib"), B.macho(deps=[("load", "@rpath/libdeep.dylib")], install_name="@rpath/libwf.dylib"))
put(os.path.join(t, "lib2", "libdeep.dylib"), B.macho())
mkdir(os.path.join(t, "lib"), 0o755)
P = pol(t, platform="darwin")
C.check("clean closure: the lib is found in the second rpath, the first dir is clean and not creatable, the dependency's dependency is followed",
        CL.verify_image(exe, P), [])
mkdir(os.path.join(t, "lib"), 0o777)
r = CL.verify_image(exe, P)
C.check("a WRITABLE directory EARLIER in the search order is refused although the library is not in it",
        (reasons(r), paths(r)), (["group_other_writable"], [os.path.join(t, "lib")]))
C.check("...and it is named as a search directory", {f["check"] for f in r}, {"search_dir"})
mkdir(os.path.join(t, "lib"), 0o755)
os.chmod(os.path.join(t, "lib2"), 0o777)
r = CL.verify_image(exe, P)
C.check("a writable directory HOLDING the library is refused (the 'dylib dir')", "group_other_writable" in reasons(r), True)
os.chmod(os.path.join(t, "lib2"), 0o755)
os.chmod(os.path.join(t, "lib2", "libdeep.dylib"), 0o666)
r = CL.verify_image(exe, P)
C.check("a writable transitive dependency is refused", paths(r), [os.path.join(t, "lib2", "libdeep.dylib")])
os.chmod(os.path.join(t, "lib2", "libdeep.dylib"), 0o755)
put(os.path.join(t, "lib2", "libdeep.dylib"), b"garbage")
C.check("a dependency that is not an image is just a file (no parse, still judged)", CL.verify_image(exe, P), [])
put(os.path.join(t, "lib2", "libdeep.dylib"), B.macho(deps=[("load", "/usr/lib/libz.dylib")])[:50])
C.check("a truncated image is `malformed_binary`", reasons(CL.verify_image(exe, P)), ["malformed_binary"])
put(os.path.join(t, "lib2", "libdeep.dylib"), B.macho())
os.remove(os.path.join(t, "lib2", "libdeep.dylib"))
C.check("a missing strong dependency is `unresolved`", reasons(CL.verify_image(exe, P)), ["unresolved"])
weak = put(os.path.join(t, "bin", "weakapp"), B.macho(deps=[("weak", "@rpath/libnone.dylib")], rpaths=["@executable_path/../lib"]))
C.check("a missing WEAK dependency is allowed when nobody can plant it", CL.verify_image(weak, P), [])
mkdir(os.path.join(t, "lib"), 0o777)
C.check("...but not when its search directory is writable", reasons(CL.verify_image(weak, P)), ["group_other_writable"])
mkdir(os.path.join(t, "lib"), 0o755)
sysapp = put(os.path.join(t, "bin", "sysapp"), B.macho(deps=[("load", "/usr/lib/libSystem.B.dylib"), ("load", "/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation")]))
C.check("macOS: /usr/lib and /System are the OS (dyld shared cache), files need not exist", CL.verify_image(sysapp, P), [])
sneaky = put(os.path.join(t, "bin", "sneaky"), B.macho(deps=[("load", "/usr/lib/../../tmp/libx.dylib")]))
C.check("macOS: /usr/lib/../.. is not the OS", len(CL.verify_image(sneaky, P)) > 0, True)
C.check("on Linux the macOS OS prefixes mean nothing", reasons(CL.verify_image(sysapp, pol(t, platform="linux"))), ["unresolved"])
rel = put(os.path.join(t, "bin", "relapp"), B.macho(deps=[("load", "libx.dylib")]))
C.check("a relative install name is refused", reasons(CL.verify_image(rel, P)), ["unresolvable_search_entry", "unresolved"])
loop_a = put(os.path.join(t, "lib2", "a.dylib"), B.macho(deps=[("load", "@loader_path/b.dylib")]))
put(os.path.join(t, "lib2", "b.dylib"), B.macho(deps=[("load", "@loader_path/a.dylib")]))
C.check("a dependency cycle terminates", CL.verify_image(loop_a, P), [])

print("# ELF closure")
t = tree()
dirs = [mkdir(os.path.join(t, "usr", "lib")), mkdir(os.path.join(t, "lib"))]
eexe = put(os.path.join(t, "opt", "bin", "app"), B.elf(needed=["libwf.so.1"], runpath=["$ORIGIN/../lib", os.path.join(t, "lib")],
                                                         interp=os.path.join(t, "lib", "ld.so")))
put(os.path.join(t, "lib", "ld.so"), B.elf())
put(os.path.join(t, "lib", "libwf.so.1"), B.elf(needed=["libdeep.so"], runpath=["$ORIGIN"]))
mkdir(os.path.join(t, "opt", "lib"), 0o755)
LP = pol(t, platform="linux")
r = CL.verify_image(eexe, LP)
C.check("ELF: a library found later, earlier $ORIGIN dir clean+uncreatable, interp judged; its own missing dep is unresolved",
        reasons(r), ["unresolved"])
put(os.path.join(t, "lib", "libdeep.so"), B.elf())
C.check("ELF: clean closure (RUNPATH, $ORIGIN, PT_INTERP, transitive)", CL.verify_image(eexe, LP), [])
mkdir(os.path.join(t, "opt", "lib"), 0o777)
r = CL.verify_image(eexe, LP)
C.check("ELF: a writable $ORIGIN/../lib earlier in RUNPATH is refused", (reasons(r), paths(r)), (["group_other_writable"], [os.path.join(t, "opt", "lib")]))
mkdir(os.path.join(t, "opt", "lib"), 0o755)
os.chmod(os.path.join(t, "lib", "ld.so"), 0o777)
C.check("ELF: a writable PT_INTERP is refused", paths(CL.verify_image(eexe, LP)), [os.path.join(t, "lib", "ld.so")])
os.chmod(os.path.join(t, "lib", "ld.so"), 0o755)

# ── 5. environment, Python, git, Lima ─────────────────────────────────────────────────────────────
print("# environment")
C.check("clean environment", CL.check_environment({"PATH": "/usr/bin", "HOME": "/h"}), [])
r = CL.check_environment({"PYTHONPATH": "/x", "DYLD_LIBRARY_PATH": "/y", "LD_PRELOAD": "/z", "LDFLAGS": "-L", "PYTHONHOME": "/h"})
C.check("PYTHON*, DYLD_*, LD_* named; LDFLAGS is not LD_", sorted(f["path"] for f in r), ["DYLD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH"])
C.check("bytes keys (posix.environ)", [f["path"] for f in CL.check_environment({b"PYTHONSTARTUP": b"x"})], ["PYTHONSTARTUP"])

print("# python")


class Flags:
    def __init__(self, isolated=1, no_site=1):
        self.isolated, self.no_site = isolated, no_site


def pyenv(clean=True):
    t = tree()
    exe = put(os.path.join(t, "py", "bin", "python3"), B.macho(deps=[("load", "/usr/lib/libSystem.B.dylib")]) if sys.platform == "darwin" else B.elf())
    std = mkdir(os.path.join(t, "py", "lib", "python3"))
    put(os.path.join(std, "os.py"), b"# os\n")
    dyn = mkdir(os.path.join(std, "lib-dynload"))
    put(os.path.join(dyn, "_x.so"), B.macho(deps=[("load", "/usr/lib/libSystem.B.dylib")]) if sys.platform == "darwin" else B.elf())
    pkg = mkdir(os.path.join(t, "pkg"))
    put(os.path.join(pkg, "mod.py"), b"# m\n")
    return t, dict(interpreter=exe, executable=exe, prefixes=[os.path.join(t, "py")], paths=[std, dyn, pkg],
                   modules=[os.path.join(std, "os.py"), os.path.join(dyn, "_x.so"), os.path.join(pkg, "mod.py")], flags=Flags())


t, kw = pyenv()
PP = pol(t, platform=sys.platform)
C.check("a clean installation passes the Python checks", CL.check_python(PP, **kw), [])
C.check("...and the native check (interpreter + extension modules)",
        CL.check_native_modules(PP, exe=kw["executable"], modules=kw["modules"]), [])
r = CL.check_python(PP, **dict(kw, flags=Flags(isolated=0)))
C.check("not isolated: refused", reasons(r), ["not_isolated_no_site"])
r = CL.check_python(PP, **dict(kw, flags=Flags(no_site=0)))
C.check("site enabled: refused", reasons(r), ["not_isolated_no_site"])
r = CL.check_python(PP, **dict(kw, interpreter=os.path.join(t, "other-python")))
C.check("not the recorded interpreter", "not_the_recorded_interpreter" in reasons(r), True)
put(os.path.join(t, "pkg", "evil.pth"), b"import os\n")
r = CL.check_python(PP, **kw)
C.check("a planted .pth in a sys.path directory is refused, naming the file", (reasons(r), paths(r)),
        (["pth_file"], [os.path.join(t, "pkg", "evil.pth")]))
os.remove(os.path.join(t, "pkg", "evil.pth"))
pyc = os.path.join(t, "pkg", "__pycache__")
put(os.path.join(pyc, "mod.cpython-313.pyc"), b"\0\0", 0o644)
os.chmod(pyc, 0o777)
r = CL.check_python(PP, **kw)
C.check("a writable __pycache__ beside a loaded module is refused", (reasons(r), pyc in paths(r)), (["group_other_writable"], True))
os.chmod(pyc, 0o755)
os.chmod(os.path.join(pyc, "mod.cpython-313.pyc"), 0o666)
C.check("a writable .pyc inside it is refused", paths(CL.check_python(PP, **kw)), [os.path.join(pyc, "mod.cpython-313.pyc")])
os.chmod(os.path.join(pyc, "mod.cpython-313.pyc"), 0o644)
C.check("a clean __pycache__ passes", CL.check_python(PP, **kw), [])
put(os.path.join(t, "py", "pyvenv.cfg"), b"home = /evil\n")
C.check("pyvenv.cfg redirection is refused", reasons(CL.check_python(PP, **kw)), ["pyvenv_cfg"])
os.remove(os.path.join(t, "py", "pyvenv.cfg"))
mkdir(os.path.join(t, "pkg"), 0o777)
r = CL.check_python(PP, **kw)
C.check("a writable sys.path entry is refused", os.path.join(t, "pkg") in paths(r), True)
mkdir(os.path.join(t, "pkg"), 0o755)
r = CL.check_python(PP, **dict(kw, paths=kw["paths"] + [os.path.join(t, "pkg", "gone.zip")]))
C.check("a sys.path entry that does not exist is fine while nobody can create it", r, [])
mkdir(os.path.join(t, "pkg"), 0o777)
r = CL.check_python(PP, **dict(kw, paths=[os.path.join(t, "pkg", "gone.zip")]))
C.check("...and refused when its directory is writable (a zip could be planted)", os.path.join(t, "pkg") in paths(r), True)

print("# git")
t = tree()
gexe = put(os.path.join(t, "git", "bin", "git"), B.macho(deps=[("load", "/usr/lib/libSystem.B.dylib")]) if sys.platform == "darwin" else B.elf())
core = mkdir(os.path.join(t, "git", "libexec", "git-core"))
put(os.path.join(core, "git-upload-pack"), B.macho() if sys.platform == "darwin" else B.elf())
put(os.path.join(core, "git-sh-setup"), b"#!/bin/sh\n")
GP = pol(t, platform=sys.platform)
C.check("git binary + exec-path tree clean", CL.check_git(GP, git=gexe, exec_path=core), [])
os.chmod(os.path.join(core, "git-sh-setup"), 0o777)
C.check("a writable file in the git exec path is refused", paths(CL.check_git(GP, git=gexe, exec_path=core)), [os.path.join(core, "git-sh-setup")])
os.chmod(os.path.join(core, "git-sh-setup"), 0o755)
C.check("git not recorded is a finding (never discovered by running git)", reasons(CL.check_git(GP, git=None)), ["not_recorded"])
os.chmod(os.path.join(t, "git", "bin"), 0o775)
C.check("a group-writable git directory is refused", os.path.join(t, "git", "bin") in paths(CL.check_git(GP, git=gexe)), True)
os.chmod(os.path.join(t, "git", "bin"), 0o755)

print("# lima")
t = tree()
limactl = put(os.path.join(t, "lima", "bin", "limactl"), B.macho() if sys.platform == "darwin" else B.elf())
cfg = put(os.path.join(t, "home", "i", "lima.yaml"), b"images: []\nmounts: []\nportForwards:\n- guestSocket: /run/docker.sock\n  hostSocket: /h/d.sock\n", 0o644)
LPol = pol(t, platform=sys.platform)
C.check("lima: no mounts, socket-only port forwards", CL.check_lima(LPol, limactl=limactl, share=os.path.join(t, "lima"), home=os.path.join(t, "home"), instance_config=cfg), [])
put(cfg, b"mounts:\n- location: ~\n", 0o644)
C.check("lima: a mount is refused", reasons(CL.check_lima(LPol, instance_config=cfg)), ["mounts_not_empty"])
put(cfg, b"mounts: []\nportForwards:\n- guestPort: 80\n  hostPort: 8080\n", 0o644)
C.check("lima: a TCP port forward is refused", reasons(CL.check_lima(LPol, instance_config=cfg)), ["tcp_port_forward"])
put(cfg, b"mounts: []   # none\n", 0o644)
C.check("lima: a trailing comment is not a mount", CL.check_lima(LPol, instance_config=cfg), [])

# ── 6. the planted components, each through the whole second stage → closure_unverified ───────────
print("# planted components -> closure_unverified (AC-16.1)")
T_EVIL = {}


def stage(t, kw, **over):
    args = dict(interpreter=kw["interpreter"], executable=kw["executable"], prefixes=kw["prefixes"], sys_paths=kw["paths"],
                modules=kw["modules"], flags=kw["flags"], git=kw["interpreter"], env={"PATH": "/usr/bin"})
    args.update(over)
    return CL.second_stage(pol(t, platform=sys.platform), **args)


t, kw = pyenv()
C.check("baseline: the whole second stage is clean on the fixture installation", stage(t, kw), [])
CL.require([])


def refused(desc, findings, needle):
    e = None
    try:
        CL.require(findings)
    except WorkerError as err:
        e = err
    C.check(desc + ": code", e.code if e else None, "closure_unverified")
    C.true(desc + ": names the path (%s)" % needle, e is not None and needle in e.message and needle in str(e.detail.get("path")) + str(e.detail["findings"]))


# dylib dir
if sys.platform == "darwin":
    t, kw = pyenv()
    libdir = mkdir(os.path.join(t, "py", "lib"))
    put(os.path.join(t, "py", "bin", "python3"), B.macho(deps=[("load", "@rpath/libpy.dylib")], rpaths=["@executable_path/../lib"]))
    put(os.path.join(libdir, "libpy.dylib"), B.macho())
    C.check("fixture interpreter with an @rpath dylib: clean", stage(t, kw), [])
    os.chmod(libdir, 0o777)
    refused("planted writable dylib dir", stage(t, kw), libdir)
else:
    t, kw = pyenv()
    libdir = mkdir(os.path.join(t, "py", "lib"))
    put(os.path.join(t, "py", "bin", "python3"), B.elf(needed=["libpy.so"], runpath=["$ORIGIN/../lib"]))
    put(os.path.join(libdir, "libpy.so"), B.elf())
    C.check("fixture interpreter with a RUNPATH library: clean", stage(t, kw), [])
    os.chmod(libdir, 0o777)
    refused("planted writable library dir", stage(t, kw), libdir)
t, kw = pyenv()
put(os.path.join(t, "pkg", "x.pth"), b"import os\n")
refused("planted .pth", stage(t, kw), os.path.join(t, "pkg", "x.pth"))
t, kw = pyenv()
pyc = os.path.join(t, "pkg", "__pycache__")
put(os.path.join(pyc, "mod.cpython-313.pyc"), b"\0\0", 0o644)
os.chmod(pyc, 0o777)
refused("planted writable __pycache__", stage(t, kw), pyc)
t, kw = pyenv()
evil = mkdir(os.path.join(t, "evil"), 0o777)
os.rename(os.path.join(t, "pkg"), os.path.join(evil, "pkg"))
os.symlink(os.path.join(evil, "pkg"), os.path.join(t, "pkg"))
refused("symlink parent into a writable tree", stage(t, kw), evil)
t, kw = pyenv()
refused("loader environment (PYTHONPATH)", stage(t, kw, env={"PYTHONPATH": "/x"}), "PYTHONPATH")
refused("loader environment (DYLD_INSERT_LIBRARIES)", stage(t, kw, env={"DYLD_INSERT_LIBRARIES": "/x"}), "DYLD_INSERT_LIBRARIES")
refused("loader environment (LD_LIBRARY_PATH)", stage(t, kw, env={"LD_LIBRARY_PATH": "/x"}), "LD_LIBRARY_PATH")

# ── 7. no inspected binary is ever executed (exec spy) ────────────────────────────────────────────
print("# exec spy")
EVENTS = []
_WATCH = [False]
_FORBIDDEN = ("subprocess.Popen", "os.exec", "os.posix_spawn", "os.spawn", "os.system", "os.fork", "os.forkpty", "ctypes.dlopen",
              "ctypes.dlsym", "ctypes.cdata", "import")


def spy(event, args):
    if not _WATCH[0] or event not in _FORBIDDEN:
        return
    if event == "ctypes.dlopen" and args[0] is None:
        return                 # the already-loaded libc (the ACL probe); loading a FILE is what must never happen
    if event == "ctypes.dlsym" and getattr(args[0], "_name", 0) is None:
        return
    EVENTS.append((event, args))


sys.addaudithook(spy)
_WATCH[0] = True
subprocess.run([sys.executable, "-c", "pass"])
_WATCH[0] = False
C.true("the spy sees a spawn (it is able to fail)", any(e[0] == "subprocess.Popen" for e in EVENTS))
del EVENTS[:]
t, kw = pyenv()
marker = os.path.join(t, "EXECUTED")
trap = put(os.path.join(t, "lib", "libtrap.dylib" if sys.platform == "darwin" else "libtrap.so"),
           b"#!/bin/sh\ntouch %s\n" % marker.encode())
gitbin = put(os.path.join(t, "gitbin", "git"), b"#!/bin/sh\ntouch %s\n" % marker.encode())
put(os.path.join(t, "py", "bin", "python3"),
    B.macho(deps=[("load", "@executable_path/../../lib/libtrap.dylib")]) if sys.platform == "darwin"
    else B.elf(needed=["libtrap.so"], runpath=["$ORIGIN/../../lib"]))
_WATCH[0] = True
try:
    r1 = stage(t, kw, git=gitbin, git_exec_path=os.path.join(t, "lib"))
    r2 = CL.verify_image(kw["executable"], pol(t, platform=sys.platform))
    r3 = CL.check_lima(pol(t), limactl=gitbin)
finally:
    _WATCH[0] = False
C.check("no spawn, exec, fork or dlopen while inspecting binaries (%s)" % ", ".join(sorted({e[0] for e in EVENTS})), EVENTS, [])
C.true("the trap files were really inspected (the trap marker was not created)", not os.path.exists(marker))
C.true("...and their closure was walked (the stage returned findings or clean, not a skip)", isinstance(r1, list) and isinstance(r2, list) and isinstance(r3, list))

# ── 8. the real interpreter on this host ──────────────────────────────────────────────────────────
print("# the real interpreter")
real_exe = os.path.realpath(sys.executable)
kind, info = CL.inspect_image(real_exe)
C.check("the running interpreter is %s" % ("Mach-O" if sys.platform == "darwin" else "ELF"), kind, "macho" if sys.platform == "darwin" else "elf")
if sys.platform == "darwin":
    otool = subprocess.run(["otool", "-L", real_exe], capture_output=True, text=True).stdout
    want = sorted({ln.split(" (")[0].strip() for ln in otool.splitlines() if ln.startswith("\t")})
    got = sorted({n for s in info for k, n in s["deps"]})
    C.check("static load-command parse == otool -L on the real interpreter", got, want)
else:
    C.true("the interpreter links something (ELF DT_NEEDED or static)", isinstance(info["needed"], list))
rr = CL.verify_image(real_exe, CL.Policy(anchor="/"))
C.check("the real interpreter's closure resolves everything (no unresolved/malformed; chain findings are the host's)",
        [f for f in rr if f["reason"] in ("unresolved", "malformed_binary", "unresolvable_search_entry")], [])
print("# INFO real interpreter chain findings on this host: %s" % sorted({(f["reason"], f["path"]) for f in rr})[:6])


# ── 9. the first stage in forge-worker.py (plan §5.3: sys + posix only, before any forgeworker import) ──
print("# first stage")
import ast  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import shutil  # noqa: E402

SCRIPTS = os.path.dirname(HERE)
FW_PATH = os.path.join(SCRIPTS, "forge-worker.py")
spec_ = importlib.util.spec_from_file_location("forge_worker_under_test", FW_PATH)
FW = importlib.util.module_from_spec(spec_)
spec_.loader.exec_module(FW)          # defining the functions must run nothing (no main at import)

src = open(FW_PATH).read()
tree_ = ast.parse(src)
top_imports = sorted(a.name for n in tree_.body if isinstance(n, ast.Import) for a in n.names)
C.check("module level imports only sys and posix", top_imports, ["posix", "sys"])
fs_funcs = {n.name: n for n in tree_.body if isinstance(n, ast.FunctionDef) and n.name.startswith("_fs_") or
            isinstance(n, ast.FunctionDef) and n.name == "first_stage"}
C.true("the first-stage functions exist", "first_stage" in fs_funcs and len(fs_funcs) >= 3)
nested = [n for f in fs_funcs.values() for n in ast.walk(f) if isinstance(n, (ast.Import, ast.ImportFrom))]
C.check("no first-stage function imports anything", nested, [])
allowed = set(dir(__builtins__) if not isinstance(__builtins__, dict) else __builtins__) | {"sys", "posix"} | set(fs_funcs) | \
    {n.id for f in fs_funcs.values() for n in ast.walk(f) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)} | \
    {a.arg for f in fs_funcs.values() for n in ast.walk(f) if isinstance(n, ast.arguments) for a in n.args + n.kwonlyargs} | \
    {n.name for f in fs_funcs.values() for n in ast.walk(f) if isinstance(n, ast.FunctionDef)} | {"Refused"} | \
    {a.arg for f in fs_funcs.values() for n in ast.walk(f) if isinstance(n, ast.Lambda) for a in n.args.args}
used = {n.id for f in fs_funcs.values() for n in ast.walk(f) if isinstance(n, ast.Name)} - {"_FS_ENV_PREFIXES"} - \
    {h.name for f in fs_funcs.values() for h in ast.walk(f) if isinstance(h, ast.ExceptHandler) and h.name}
C.check("the first stage references nothing but builtins, sys, posix and itself", sorted(used - allowed), [])


class FFlags:
    def __init__(self, isolated=1, no_site=1):
        self.isolated, self.no_site = isolated, no_site


def fs_tree():
    t = tree()
    exe = put(os.path.join(t, "py", "bin", "python3"))
    std = mkdir(os.path.join(t, "py", "lib", "python3"))
    pkg = mkdir(os.path.join(t, "pkg"))
    put(os.path.join(pkg, "forge-worker.py"), b"#\n")
    return t, dict(flags=FFlags(), environ={b"PATH": b"/usr/bin"}, executable=exe, path=[std], package_dir=pkg, owners=(0, os.geteuid()),
                   anchor=t)


def fs_refused(desc, kw, reason, path_part):
    e = None
    try:
        FW.first_stage(**kw)
    except FW.Refused as err:
        e = err
    C.check(desc + ": refused", (e.reason, path_part in e.path) if e else None, (reason, True))


t, kw = fs_tree()
C.check("clean fixture installation passes the first stage", FW.first_stage(**kw), None)
fs_refused("not isolated", dict(kw, flags=FFlags(isolated=0)), "not_isolated_no_site", "<flags>")
fs_refused("site enabled", dict(kw, flags=FFlags(no_site=0)), "not_isolated_no_site", "<flags>")
for var in (b"PYTHONPATH", b"PYTHONSTARTUP", b"DYLD_INSERT_LIBRARIES", b"DYLD_LIBRARY_PATH", b"LD_PRELOAD", b"LD_LIBRARY_PATH"):
    fs_refused("environment %s" % var.decode(), dict(kw, environ={b"PATH": b"/x", var: b"/evil"}), "forbidden_variable", var.decode())
C.check("LDFLAGS is not LD_*", FW.first_stage(**dict(kw, environ={b"LDFLAGS": b"-L."})), None)
mkdir(os.path.join(t, "py", "lib", "python3"), 0o777)
fs_refused("writable sys.path entry", kw, "group_other_writable", os.path.join(t, "py", "lib", "python3"))
mkdir(os.path.join(t, "py", "lib", "python3"), 0o755)
os.chmod(kw["executable"], 0o775)
fs_refused("group-writable interpreter", kw, "group_other_writable", kw["executable"])
os.chmod(kw["executable"], 0o755)
mkdir(os.path.join(t, "py", "bin"), 0o777)
fs_refused("writable directory of the interpreter", kw, "group_other_writable", os.path.join(t, "py", "bin"))
mkdir(os.path.join(t, "py", "bin"), 0o755)
mkdir(kw["package_dir"], 0o777)
fs_refused("writable package directory", kw, "group_other_writable", kw["package_dir"])
mkdir(kw["package_dir"], 0o755)
evil = os.path.join(t, "evil")
put(os.path.join(evil, "forge-worker.py"), b"#\n")
mkdir(evil, 0o777)
linkpkg = os.path.join(t, "linkpkg")
os.symlink(evil, linkpkg)
fs_refused("package directory reached through a symlink into a writable tree", dict(kw, package_dir=linkpkg), "group_other_writable", evil)
os.symlink(os.path.join(t, "py", "lib", "python3"), os.path.join(t, "okpath"))
C.check("a symlink to a clean directory is fine", FW.first_stage(**dict(kw, path=[os.path.join(t, "okpath")])), None)
fs_refused("relative sys.path entry", dict(kw, path=[""]), "not_absolute", "")
C.check("a sys.path entry that does not exist (a zip) in a clean directory is fine", FW.first_stage(**dict(kw, path=[os.path.join(t, "py", "lib", "python313.zip")])), None)
mkdir(os.path.join(t, "py", "lib"), 0o777)
fs_refused("a missing sys.path entry whose parent is writable (a zip could be planted)", dict(kw, path=[os.path.join(t, "py", "lib", "python313.zip")]),
           "group_other_writable", os.path.join(t, "py", "lib"))
mkdir(os.path.join(t, "py", "lib"), 0o755)
e = None
try:
    FW.first_stage(**dict(kw, owners=(os.geteuid() + 1,)))
except FW.Refused as err:
    e = err
C.check("owner not root or the service uid", e.reason if e else None, "owner")
# parity: the first stage and the second stage's path rule agree on the same fixtures
for mode_ in (0o755, 0o775, 0o757, 0o777):
    mkdir(os.path.join(t, "py", "lib", "python3"), mode_)
    a = FW_ok = True
    try:
        FW.first_stage(**kw)
    except FW.Refused:
        a = False
    b = not CL.check_path(os.path.join(t, "py", "lib", "python3"), pol(t), "x")
    C.check("parity with closure.check_path at mode %04o" % mode_, a, b)
mkdir(os.path.join(t, "py", "lib", "python3"), 0o755)

print("# first stage, real processes")
BASE = [FW_PATH]
env_clean = {"PATH": "/usr/bin:/bin"}


def run_py(py, script, args=(), env=None, flags=("-I", "-S"), extra=()):
    return subprocess.run([py, *flags, *extra, script, *args], capture_output=True, text=True, env=env if env is not None else env_clean,
                          cwd=ROOT, timeout=120)


def imported(stderr):
    return {ln.split("|")[-1].strip() for ln in stderr.splitlines() if ln.startswith("import time:") and "|" in ln} - {"imported package", "module"}


base = subprocess.run([sys.executable, "-I", "-S", "-X", "importtime", "-c", "pass"], capture_output=True, text=True, env=env_clean)
baseline = imported(base.stderr)
C.true("baseline of `-I -S` imports measured", len(baseline) > 5)
for var, val in (("PYTHONPATH", "/evil"), ("DYLD_LIBRARY_PATH", "/evil"), ("LD_PRELOAD", "/evil/x.so")):
    r = run_py(sys.executable, FW_PATH, ["check"], env=dict(env_clean, **{var: val}), extra=("-X", "importtime"))
    out = json.loads(r.stdout)
    C.check("real process, %s set: exit 3, closure_unverified naming it" % var, (r.returncode, out["error"]["code"], out["error"]["detail"]["path"]), (3, "closure_unverified", var))
    C.check("...and nothing was imported beyond the `-I -S` baseline (no os, json, forgeworker, forgerun)", sorted(imported(r.stderr) - baseline), [])
r = run_py(sys.executable, FW_PATH, ["check"], flags=())
out = json.loads(r.stdout)
C.check("real process without -I -S: exit 3, not_isolated_no_site", (r.returncode, out["error"]["detail"]["reason"]), (3, "not_isolated_no_site"))
r = run_py(sys.executable, FW_PATH, ["check"], flags=("-I",))
C.check("real process with -I but site enabled: exit 3", r.returncode, 3)

# a passing first stage needs an interpreter whose chain is clean on this host
good_py = None
for cand in (sys.executable, "/usr/bin/python3", "/usr/bin/python3.12", "/usr/local/bin/python3"):
    if cand and os.path.exists(cand):
        pt = tree()
        inst = os.path.join(pt, "pkg")
        shutil.copytree(os.path.join(SCRIPTS, "forgeworker"), os.path.join(inst, "forgeworker"), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(SCRIPTS, "forgerun"), os.path.join(inst, "forgerun"), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(FW_PATH, os.path.join(inst, "forge-worker.py"))
        for dp, dn, fn in os.walk(inst):
            os.chmod(dp, 0o755)
            for n in fn:
                os.chmod(os.path.join(dp, n), 0o644)
        os.chmod(os.path.join(inst, "forge-worker.py"), 0o755)
        # the tmp root must be reachable by the clean-chain rule: it is not group/other-writable (private mkdtemp)
        r = run_py(cand, os.path.join(inst, "forge-worker.py"), ["check"])
        if r.returncode == 0:
            good_py, good_inst = cand, inst
            break
        why = json.loads(r.stdout)["error"]["detail"] if r.stdout.strip() else r.stderr[:200]
        print("# INFO %s does not pass the first stage on this host: %s" % (cand, why))
# a planted forgeworker package that would leave a marker if it were ever imported, in a writable package directory
t = tree()
shutil.copy(FW_PATH, put(os.path.join(t, "pkg", "forge-worker.py"), b""))
shutil.copy(FW_PATH, os.path.join(t, "pkg", "forge-worker.py"))
marker = os.path.join(t, "IMPORTED")
put(os.path.join(t, "pkg", "forgeworker", "__init__.py"), ("open(%r, 'w').close()\n" % marker).encode(), 0o644)
put(os.path.join(t, "pkg", "forgerun", "__init__.py"), ("open(%r, 'w').close()\n" % marker).encode(), 0o644)
os.chmod(os.path.join(t, "pkg"), 0o777)
for cmd in (["check"], ["doctor", "--state-dir", os.path.join(t, "state")]):
    r = run_py(good_py or sys.executable, os.path.join(t, "pkg", "forge-worker.py"), cmd)
    out = json.loads(r.stdout) if r.stdout.strip() else {}
    C.check("writable package dir (%s): exit 3 and the trap package is never imported" % cmd[0],
            (r.returncode, out.get("error", {}).get("code"), os.path.exists(marker)), (3, "closure_unverified", False))
    if good_py:
        C.true("...naming the package directory", os.path.join(t, "pkg") in out.get("error", {}).get("detail", {}).get("path", ""))

if good_py is None:
    print("# SKIPPED: no interpreter on this host passes the first stage (its chain is group-writable or carries an ACL); the passing-path "
          "process tests did not run. This is not a verification of them (the Linux container run covers them).")
else:
    r = run_py(good_py, os.path.join(good_inst, "forge-worker.py"), ["check"])
    out = json.loads(r.stdout)
    C.check("a clean installation under `-I -S`: check exits 0", (r.returncode, out["ok"], out["stage"]), (0, True, "first"))
    r = run_py(good_py, os.path.join(good_inst, "forge-worker.py"), ["bogus"])
    C.check("an unknown command is usage (exit 2)", r.returncode, 2)
    r = run_py(good_py, os.path.join(good_inst, "forge-worker.py"), ["doctor"])
    C.check("doctor without --state-dir is usage (exit 2)", r.returncode, 2)
    # doctor end to end: a node provisioned for THIS interpreter
    from forgeworker import node as NODE  # noqa: E402
    sd = os.path.join(ROOT, "e2e-state")
    os.makedirs(sd, mode=0o700)
    NODE.provision(sd, profile="trusted_development", service_uid=os.geteuid(), interpreter=os.path.realpath(good_py),
                   git=shutil.which("git"), reader=NODE.default_layers() if sys.platform in ("darwin",) or os.path.exists("/etc/wellforge/product_uuid") else
                   type("L", (), {"physical_host": lambda s: "h", "os_install": lambda s: "o", "boot_session": lambda s: "b", "boot_time": lambda s: None})(),
                   allow_sticky=True)
    r = run_py(good_py, os.path.join(good_inst, "forge-worker.py"), ["doctor", "--state-dir", sd])
    rep = json.loads(r.stdout)
    C.check("doctor via the CLI: JSON report, exit 0 iff ok, 1 otherwise", (r.returncode, [c["name"] for c in rep["checks"]][:2]),
            (0 if rep["ok"] else 1, ["node", "invocation"]))
    node_ok = sys.platform == "darwin" or os.path.exists("/etc/wellforge/product_uuid")
    nc = [c for c in rep["checks"] if c["name"] == "node"][0]
    C.check("doctor via the CLI: node.json loaded and the binding held (Linux without the provisioned DMI copy: unverifiable)",
            (nc["ok"], nc.get("code")), (True, None) if node_ok else (False, "unverifiable"))
    r2 = run_py(good_py, os.path.join(good_inst, "forge-worker.py"), ["doctor", "--state-dir", sd, "--obligations"])
    C.check("--obligations is accepted and the report carries the key", "obligations" in json.loads(r2.stdout), True)

T.cleanup(ROOT)
C.done()
