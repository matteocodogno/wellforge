"""Closure verification, second stage (WF-008 T3; plan §5.3, M6, S-D2). Standard library only.

**Misconfiguration detection, not proof.** A process cannot prove the integrity of an interpreter and
libraries it already loaded; the root of trust is the protected installation launched by its service
definition (absolute interpreter, `-I -S`, empty environment; WF-008B). These checks find what a careless
or hostile principal left writable. They never execute an inspected binary: binaries are PARSED (own stdlib
Mach-O / ELF readers over `pread`), nothing is spawned, `dlopen`ed or imported on their behalf.

* **Path rule (1)**: the full chain of a trusted path, from `/` (or a test `anchor`), every component -
  symlinks included, followed and re-checked - is owned by root or the service identity, not group/other
  writable (sticky included: a sticky directory is still somebody else's), and carries no ACL.
* **Static load-command inspection (3)**: Mach-O `LC_LOAD_DYLIB`/`LC_LOAD_WEAK_DYLIB`/`LC_REEXPORT_DYLIB`/
  `LC_LOAD_UPWARD_DYLIB`/`LC_LAZY_LOAD_DYLIB` + `LC_RPATH` (`@rpath`, `@loader_path`, `@executable_path`);
  ELF `PT_INTERP`, `DT_NEEDED`, `DT_RUNPATH`, `DT_RPATH` (`$ORIGIN`) and the loader's default directories. Every
  resolved library, and EVERY DIRECTORY EARLIER IN ITS SEARCH ORDER (where a planted library would win), must pass
  the path rule. `/usr/lib` and `/System` on macOS (sealed system volume, dyld shared cache: the file need not
  exist) are accepted as the OS. Stated limit: `ld.so.cache`/`ld.so.conf` are not parsed, so a library the
  default directories do not hold is `unresolved` (fail closed).
* **Python (2)**: the interpreter is the recorded one, `sys.prefix`/stdlib/`lib-dynload`/every `sys.path`
  entry/every loaded module file pass the path rule, no `pyvenv.cfg` redirection, no `.pth` file in any
  `sys.path` directory, no writable `__pycache__` beside a loaded module, native extension modules inspected as (3).
* **Environment (5)**: no `PYTHON*`, `DYLD_*`, `LD_*` variable.
* **Failure** is `closure_unverified` naming the path (`require`); `findings` are `{"path", "check", "reason", ...}`.

Not here: code-signature validation and `dlopen` tracing (plan §15), the Docker socket/runtime checks that
need a daemon (T4-T7), making the checks pass (WF-008B).
"""
from __future__ import annotations

import errno
import os
import stat
import struct
import sys

from .errors import WorkerError

MAX_LIBS = 512                 # distinct images inspected in one closure
MAX_HEADERS = 1 << 20          # Mach-O load commands / ELF program headers + dynamic section
MAX_STRTAB = 16 << 20
MAX_NAME = 1024
_OS_PREFIXES_DARWIN = ("/usr/lib/", "/System/")
_ENV_PREFIXES = ("PYTHON", "DYLD_", "LD_")

# Mach-O
_MH = {0xFEEDFACE: ("<", 4), 0xCEFAEDFE: (">", 4), 0xFEEDFACF: ("<", 8), 0xCFFAEDFE: (">", 8)}
_FAT = {0xCAFEBABE: 20, 0xCAFEBABF: 32}
_LC_DEP = {0xC: "load", 0x80000018: "weak", 0x8000001F: "reexport", 0x80000023: "upward", 0x20: "lazy"}
_LC_RPATH = 0x8000001C
# ELF
_PT_LOAD, _PT_DYNAMIC, _PT_INTERP = 1, 2, 3
_DT_NULL, _DT_NEEDED, _DT_STRTAB, _DT_STRSZ, _DT_RPATH, _DT_RUNPATH = 0, 1, 5, 10, 15, 29


class FormatError(Exception):
    """A file that claims to be a Mach-O/ELF image but cannot be read as one: never trusted."""


# ── findings ─────────────────────────────────────────────────────────────────────────────

def finding(path, check, reason, **extra):
    d = {"path": path, "check": check, "reason": reason}
    d.update(extra)
    return d


def require(findings):
    """`closure_unverified` naming the first finding's path (and carrying the rest); nothing when clean."""
    if not findings:
        return
    first = findings[0]
    raise WorkerError("closure_unverified", "%s: %s (%s)" % (first["path"], first["reason"], first["check"]),
                      {"path": first["path"], "reason": first["reason"], "check": first["check"],
                       "findings": findings[:50], "count": len(findings)})


# ── the path rule ────────────────────────────────────────────────────────────────────────

_LIBC = []


def _libc():
    """The already-loaded libc (`dlopen(NULL)`), once: never a file named by anything inspected."""
    if not _LIBC:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.acl_get_link_np.restype = ctypes.c_void_p
        libc.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
        libc.acl_free.argtypes = [ctypes.c_void_p]
        _LIBC.append(libc)
    return _LIBC[0]


def _acl_darwin(path):
    import ctypes
    libc = _libc()
    ptr = libc.acl_get_link_np(os.fsencode(path), 0x100)        # ACL_TYPE_EXTENDED
    if ptr:
        libc.acl_free(ptr)
        return True
    err = ctypes.get_errno()
    if err in (errno.ENOENT, errno.EINVAL, errno.ENOTSUP):      # no ACL on this file (or none possible)
        return False
    raise OSError(err, os.strerror(err), path)


def _acl_linux(path):
    for name in ("system.posix_acl_access", "system.posix_acl_default"):
        try:
            os.getxattr(path, name, follow_symlinks=False)
            return True
        except OSError as e:
            if e.errno not in (errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOENT, errno.EINVAL):
                raise
    return False


def default_acl_probe(platform=None):
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        return _acl_darwin
    if platform.startswith("linux"):
        return _acl_linux
    return None                                                 # unknown platform: ACLs are not inspected (stated)


class Policy:
    """Who may own what. `owners` default root and the effective uid. `anchor` (tests only: a fixture tree
    below a sticky `/tmp`) skips the components ABOVE it; the production path (`doctor`, the first stage)
    never sets it, so the chain runs to `/`. `acl_probe(path) -> bool` (None: not inspected)."""

    def __init__(self, owners=None, anchor=None, acl_probe="default", os_prefixes=None, platform=None):
        self.owners = frozenset((0, os.geteuid())) if owners is None else frozenset(owners)
        self.anchor = anchor
        self.platform = sys.platform if platform is None else platform
        self.acl_probe = default_acl_probe() if acl_probe == "default" else acl_probe   # the HOST's ACLs, whatever loader `platform` is modelled
        self.os_prefixes = (_OS_PREFIXES_DARWIN if self.platform == "darwin" else ()) \
            if os_prefixes is None else tuple(os_prefixes)
        self._cache = {}

    def checked(self, path):
        """Is `path` (absolute, normalized) at or below the anchor, so that its own attributes are judged?"""
        a = self.anchor
        return a is None or path == a or path.startswith(a.rstrip("/") + "/")

    def is_os(self, path):
        return any(path.startswith(p) for p in self.os_prefixes) and os.path.normpath(path) == path


def _split(path):
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        return None
    parts = path[1:].split("/") if path != "/" else []
    if any(p in ("", ".", "..") for p in parts):
        return None
    return parts


def _judge(policy, path, st, subject, check, leaf):
    """Findings for ONE existing component."""
    out = []
    if not policy.checked(path):
        return out
    if st.st_uid not in policy.owners:
        out.append(finding(path, check, "owner", uid=st.st_uid, subject=subject))
    if not stat.S_ISLNK(st.st_mode):
        if st.st_mode & 0o022:
            out.append(finding(path, check, "group_other_writable", mode="%04o" % (st.st_mode & 0o7777), subject=subject))
        if policy.acl_probe is not None:
            try:
                if policy.acl_probe(path):
                    out.append(finding(path, check, "acl", subject=subject))
            except OSError as e:
                out.append(finding(path, check, "acl_unreadable", error=str(e), subject=subject))
    return out


def check_path(path, policy, check="path", *, must_exist=True, depth=0, _subject=None):
    """The path rule over `path`: every component from `/` is judged, symlinks are followed (their target chain is
    judged too, so a symlinked parent into a writable tree is refused). Returns findings; `[]` is clean."""
    subject = _subject or path
    parts = _split(path)
    if parts is None:
        return [finding(str(path), check, "not_normalized", subject=subject)]
    if depth > 16:
        return [finding(path, check, "symlink_loop", subject=subject)]
    cur, out = "/", []
    try:
        st = os.lstat("/")
    except OSError as e:
        return [finding("/", check, "unreadable", error=str(e), subject=subject)]
    out.extend(_judge_cached(policy, "/", st, subject, check))
    for i, comp in enumerate(parts):
        nxt = (cur.rstrip("/") + "/" + comp)
        try:
            st = os.lstat(nxt)
        except FileNotFoundError:
            if must_exist or i < len(parts) - 1:
                out.append(finding(nxt, check, "missing", subject=subject))
            return out
        except OSError as e:
            out.append(finding(nxt, check, "unreadable", error=str(e), subject=subject))
            return out
        out.extend(_judge_cached(policy, nxt, st, subject, check))
        if stat.S_ISLNK(st.st_mode):
            try:
                target = os.readlink(nxt)
            except OSError as e:
                out.append(finding(nxt, check, "unreadable", error=str(e), subject=subject))
                return out
            base = target if target.startswith("/") else os.path.join(cur, target)
            rest = parts[i + 1:]
            resolved = os.path.normpath(base) if not rest else os.path.normpath(os.path.join(base, *rest))
            out.extend(check_path(resolved, policy, check, must_exist=must_exist, depth=depth + 1, _subject=subject))
            return out
        if i < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            out.append(finding(nxt, check, "not_directory", subject=subject))
            return out
        cur = nxt
    return out


def _judge_cached(policy, path, st, subject, check):
    key = (path, st.st_dev, st.st_ino, st.st_mode, st.st_uid, check, subject if path == subject else None)
    hit = policy._cache.get(key)
    if hit is None:
        hit = policy._cache[key] = _judge(policy, path, st, subject, check, False)
    return hit


def check_creatable(path, policy, check):
    """A file that does NOT exist where a loader would look for it: nobody untrusted may be able to create it,
    i.e. its nearest existing ancestor directory passes the path rule (and is not writable)."""
    parts = _split(path)
    if parts is None:
        return [finding(str(path), check, "not_normalized")]
    cur = path
    while True:
        if os.path.lexists(cur):
            break
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return check_path(cur, policy, check)


def real(path):
    return os.path.realpath(path)


# ── Mach-O ───────────────────────────────────────────────────────────────────────────────

class Source:
    """Random-access bytes: a file (`pread`, nothing is ever executed or mapped as code) or an in-memory buffer."""

    def __init__(self, data=None, fd=None):
        self._data, self._fd = data, fd
        self.size = len(data) if data is not None else os.fstat(fd).st_size

    def read(self, off, n):
        if off < 0 or n < 0 or off + n > self.size:
            raise FormatError("read of %d bytes at %d beyond %d" % (n, off, self.size))
        if self._data is not None:
            return self._data[off:off + n]
        b = os.pread(self._fd, n, off)
        if len(b) != n:
            raise FormatError("short read")
        return b


def _cstr(buf, off, what):
    if off < 0 or off >= len(buf):
        raise FormatError("%s offset outside its command" % what)
    end = buf.find(b"\0", off)
    if end < 0 or end - off > MAX_NAME:
        raise FormatError("%s is not a bounded NUL-terminated string" % what)
    raw = buf[off:end]
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise FormatError("%s is not UTF-8" % what) from None
    if not s or not s.isprintable():
        raise FormatError("%s is empty or not printable" % what)
    return s


def _macho_slice(src, off):
    magic = struct.unpack(">I", src.read(off, 4))[0]
    magic_le = struct.unpack("<I", src.read(off, 4))[0]
    fmt = _MH.get(magic_le)
    if fmt is None:
        raise FormatError("not a Mach-O slice")
    e, word = fmt
    hdr = 32 if word == 8 else 28
    _m, cputype, _sub, filetype, ncmds, sizeofcmds, _flags = struct.unpack(e + "7I", src.read(off, 28))
    if sizeofcmds > MAX_HEADERS or ncmds > 65535 or sizeofcmds < ncmds * 8:
        raise FormatError("implausible Mach-O load command area")
    cmds = src.read(off + hdr, sizeofcmds)
    deps, rpaths, ident, pos = [], [], None, 0
    for _ in range(ncmds):
        if pos + 8 > len(cmds):
            raise FormatError("load command beyond the command area")
        cmd, size = struct.unpack_from(e + "II", cmds, pos)
        if size < 8 or size % 4 or pos + size > len(cmds):
            raise FormatError("bad load command size")
        body = cmds[pos:pos + size]
        if cmd in _LC_DEP or cmd == 0xD:                     # 0xD = LC_ID_DYLIB (the image's own install name)
            name_off = struct.unpack_from(e + "I", body, 8)[0]
            name = _cstr(body, name_off, "dylib name")
            if cmd == 0xD:
                ident = name
            else:
                deps.append((_LC_DEP[cmd], name))
        elif cmd == _LC_RPATH:
            rpaths.append(_cstr(body, struct.unpack_from(e + "I", body, 8)[0], "rpath"))
        pos += size
    return {"arch": cputype, "type": filetype, "deps": deps, "rpaths": rpaths, "id": ident}


def parse_macho(src):
    """Every slice of a thin or fat (universal) Mach-O: `[{"arch", "type", "deps": [(kind, name)], "rpaths", "id"}]`."""
    head = src.read(0, 4)
    big = struct.unpack(">I", head)[0]
    if big in _FAT:
        rec = _FAT[big]
        n = struct.unpack(">I", src.read(4, 4))[0]
        if not 1 <= n <= 16:
            raise FormatError("not a plausible fat header (%d architectures)" % n)
        out = []
        for i in range(n):
            ent = src.read(8 + i * rec, rec)
            if rec == 20:
                _cpu, _sub, off, size, _al = struct.unpack(">5I", ent)
            else:
                _cpu, _sub, off, size, _al, _r = struct.unpack(">IIQQII", ent)
            if off + 28 > src.size or off + size > src.size:
                raise FormatError("fat slice outside the file")
            out.append(_macho_slice(src, off))
        return out
    return [_macho_slice(src, 0)]


# ── ELF ──────────────────────────────────────────────────────────────────────────────────

def parse_elf(src):
    """`{"class", "machine", "interp", "needed": [...], "rpath": [...], "runpath": [...]}` from the program headers
    and the dynamic section (`pread` only)."""
    ident = src.read(0, 16)
    if ident[:4] != b"\x7fELF" or ident[4] not in (1, 2) or ident[5] not in (1, 2):
        raise FormatError("not an ELF image")
    is64, e = ident[4] == 2, "<" if ident[5] == 1 else ">"
    if is64:
        (_t, machine, _v, _entry, phoff, _shoff, _fl, _eh, phentsize, phnum) = struct.unpack(e + "HHIQQQIHHH", src.read(16, 42))
        phfmt, phmin = e + "IIQQQQQQ", 56
    else:
        (_t, machine, _v, _entry, phoff, _shoff, _fl, _eh, phentsize, phnum) = struct.unpack(e + "HHIIIIIHHH", src.read(16, 30))
        phfmt, phmin = e + "IIIIIIII", 32
    if phentsize < phmin or phnum > 4096 or phnum * phentsize > MAX_HEADERS:
        raise FormatError("implausible program header table")
    loads, dyn, interp = [], None, None
    for i in range(phnum):
        raw = src.read(phoff + i * phentsize, phmin)
        if is64:
            ptype, _fl, off, vaddr, _pa, filesz, _ms, _al = struct.unpack(phfmt, raw)
        else:
            ptype, off, vaddr, _pa, filesz, _ms, _fl, _al = struct.unpack(phfmt, raw)
        if ptype == _PT_LOAD:
            loads.append((vaddr, off, filesz))
        elif ptype == _PT_DYNAMIC:
            dyn = (off, filesz)
        elif ptype == _PT_INTERP:
            if filesz > MAX_NAME:
                raise FormatError("oversize interpreter name")
            interp = _cstr(src.read(off, filesz), 0, "interpreter")
    out = {"class": 64 if is64 else 32, "machine": machine, "interp": interp, "needed": [], "rpath": [], "runpath": []}
    if dyn is None:
        return out
    off, size = dyn
    if size > MAX_HEADERS:
        raise FormatError("oversize dynamic section")
    ent = 16 if is64 else 8
    raw = src.read(off, size - size % ent)
    needed, rpath, runpath, strtab, strsz = [], [], [], None, None
    for pos in range(0, len(raw), ent):
        tag, val = struct.unpack_from(e + ("qQ" if is64 else "iI"), raw, pos)
        if tag == _DT_NULL:
            break
        if tag == _DT_NEEDED:
            needed.append(val)
        elif tag == _DT_RPATH:
            rpath.append(val)
        elif tag == _DT_RUNPATH:
            runpath.append(val)
        elif tag == _DT_STRTAB:
            strtab = val
        elif tag == _DT_STRSZ:
            strsz = val
    if not (needed or rpath or runpath):
        return out
    if strtab is None or strsz is None or strsz > MAX_STRTAB:
        raise FormatError("dynamic section without a usable string table")
    foff = None
    for vaddr, poff, filesz in loads:
        if vaddr <= strtab < vaddr + filesz:
            foff = poff + (strtab - vaddr)
            break
    if foff is None:
        raise FormatError("string table outside every loadable segment")
    table = src.read(foff, min(strsz, src.size - foff))

    def name(i):
        return _cstr(table, i, "dynamic string")
    out["needed"] = [name(i) for i in needed]
    out["rpath"] = [p for i in rpath for p in name(i).split(":") if p]
    out["runpath"] = [p for i in runpath for p in name(i).split(":") if p]
    return out


# ── resolution ───────────────────────────────────────────────────────────────────────────

def _expand_macho_path(p, loader, exe):
    if p.startswith("@loader_path"):
        return os.path.normpath(os.path.dirname(loader) + p[len("@loader_path"):])
    if p.startswith("@executable_path"):
        return os.path.normpath(os.path.dirname(exe) + p[len("@executable_path"):])
    return p


def macho_candidates(name, loader, exe, rpaths):
    """The paths dyld would try, in order, for dependency `name` of `loader`; None entries are unresolvable forms."""
    if name.startswith("@rpath/"):
        rest = name[len("@rpath/"):]
        out = []
        for rp in rpaths:
            base = _expand_macho_path(rp, loader, exe)
            out.append(os.path.normpath(os.path.join(base, rest)) if base.startswith("/") else None)
        return out
    if name.startswith("@loader_path/") or name.startswith("@executable_path/"):
        return [_expand_macho_path(name, loader, exe)]
    return [name] if name.startswith("/") else [None]


def default_lib_dirs(machine=None):
    import platform
    m = machine or platform.machine() or "x86_64"
    return ["/lib/%s-linux-gnu" % m, "/usr/lib/%s-linux-gnu" % m, "/lib", "/usr/lib", "/lib64", "/usr/lib64",
            "/usr/local/lib"]


def _expand_origin(p, loader):
    if "$LIB" in p or "${LIB}" in p or "$PLATFORM" in p or "${PLATFORM}" in p:
        return None
    o = os.path.dirname(loader)
    p = p.replace("${ORIGIN}", o).replace("$ORIGIN", o)
    return os.path.normpath(p) if p.startswith("/") else None


def elf_candidates(name, loader, info, dirs):
    if "/" in name:
        return [name if name.startswith("/") else None]
    search = [] if info["runpath"] else list(info["rpath"])
    search += info["runpath"]
    out = []
    for d in search + dirs:
        d = _expand_origin(d, loader)
        out.append(os.path.join(d, name) if d else None)
    return out


# ── closure of one image ─────────────────────────────────────────────────────────────────

def _open_image(path):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise FormatError("not a regular file")
        return Source(fd=fd), fd
    except BaseException:
        os.close(fd)
        raise


def inspect_image(path):
    """`("macho", [slices])`, `("elf", info)` or `(None, None)` for a file that is neither (a script, data)."""
    src, fd = _open_image(path)
    try:
        if src.size < 4:
            return None, None
        head = src.read(0, 4)
        if head == b"\x7fELF":
            return "elf", parse_elf(src)
        if struct.unpack("<I", head)[0] in _MH or struct.unpack(">I", head)[0] in _FAT:
            try:
                return "macho", parse_macho(src)
            except FormatError:
                if struct.unpack(">I", head)[0] == 0xCAFEBABE:      # a Java class file shares the fat magic
                    return None, None
                raise
        return None, None
    finally:
        os.close(fd)


def verify_image(path, policy, *, check="library", exe=None, env_dirs=None):
    """Findings for the image at `path` and the transitive closure of its native dependencies. Never executes
    anything: images are read with `pread`. `exe` is the main executable (`@executable_path`)."""
    findings, seen, queue = [], set(), [(path, exe or path, [])]
    dirs = default_lib_dirs() if policy.platform.startswith("linux") else []
    while queue:
        img, main, inherited = queue.pop(0)
        if img in seen:
            continue
        if len(seen) >= MAX_LIBS:
            findings.append(finding(img, check, "too_many_libraries", limit=MAX_LIBS))
            break
        seen.add(img)
        if policy.is_os(img) and img != path:
            continue                                         # sealed system volume / dyld shared cache: the OS
        findings.extend(check_path(img, policy, check))
        try:
            kind, info = inspect_image(real(img))
        except (OSError, FormatError) as e:
            findings.append(finding(img, check, "malformed_binary", error=str(e)))
            continue
        if kind is None:
            continue
        for dep in _deps(kind, info, img, main, inherited, policy, dirs, check, findings):
            queue.append(dep)
    return findings


def _deps(kind, info, img, main, inherited, policy, dirs, check, findings):
    """Resolve every dependency of one image; append findings; yield `(path, main, inherited rpaths)`."""
    if kind == "elf":
        if info["interp"]:
            if info["interp"].startswith("/"):
                yield info["interp"], main, []
            else:
                findings.append(finding(img, check, "relative_interpreter", name=info["interp"]))
        for name in info["needed"]:
            cands = elf_candidates(name, img, info, dirs)
            hit = _first_existing(name, cands, policy, check, findings, img, weak=False)
            if hit:
                yield hit, main, []
        return
    seen_dep = set()
    for sl in info:
        rpaths = list(sl["rpaths"]) + list(inherited)
        for dep_kind, name in sl["deps"]:
            if (dep_kind, name) in seen_dep:
                continue
            seen_dep.add((dep_kind, name))
            cands = macho_candidates(name, img, main, rpaths)
            hit = _first_existing(name, cands, policy, check, findings, img, weak=dep_kind == "weak")
            if hit:
                yield hit, main, [_expand_macho_path(r, img, main) for r in rpaths]


def _first_existing(name, cands, policy, check, findings, loader, *, weak):
    """The first candidate that exists (or is the OS); every earlier candidate must not be creatable by an
    untrusted principal. Unresolved -> a finding (a weak dependency may be absent, but its search directories
    are still judged)."""
    for c in cands:
        if c is None:
            findings.append(finding(loader, check, "unresolvable_search_entry", dependency=name))
            continue
        if policy.is_os(c):
            return c
        if os.path.lexists(c):
            return c
        findings.extend(check_creatable(c, policy, "search_dir"))
    if not weak:
        findings.append(finding(loader, check, "unresolved", dependency=name))
    return None


# ── the second stage ─────────────────────────────────────────────────────────────────────

def check_environment(env=None):
    """(5): no `PYTHON*`, `DYLD_*`, `LD_*` variable in the environment."""
    env = os.environ if env is None else env
    out = []
    for k in sorted(env):
        ks = k.decode("utf-8", "replace") if isinstance(k, bytes) else k
        if ks.startswith(_ENV_PREFIXES):
            out.append(finding(ks, "loader_env", "forbidden_variable"))
    return out


def check_python(policy, *, interpreter, executable=None, prefixes=None, paths=None, modules=None, flags=None):
    """(2) the interpreter and everything it loads from the filesystem."""
    out = []
    flags = sys.flags if flags is None else flags
    if not (getattr(flags, "isolated", 0) and getattr(flags, "no_site", 0)):
        out.append(finding("<flags>", "interpreter", "not_isolated_no_site"))
    exe = sys.executable if executable is None else executable
    if not interpreter or real(exe) != real(interpreter):
        out.append(finding(exe, "interpreter", "not_the_recorded_interpreter", recorded=interpreter))
    out.extend(check_path(real(exe) if os.path.lexists(exe) else exe, policy, "interpreter"))
    for cfg in (os.path.join(os.path.dirname(exe), "pyvenv.cfg"), os.path.join(os.path.dirname(os.path.dirname(exe)), "pyvenv.cfg")):
        if os.path.lexists(cfg):
            out.append(finding(cfg, "interpreter", "pyvenv_cfg"))
    pre = [sys.prefix, sys.base_prefix, sys.exec_prefix] if prefixes is None else prefixes
    for p in dict.fromkeys(pre):
        out.extend(check_path(real(p), policy, "stdlib"))
    entries = list(sys.path) if paths is None else list(paths)
    for p in dict.fromkeys(entries):
        out.extend(_check_entry(p, policy))
    mods = _module_files() if modules is None else list(modules)
    pyc_dirs = set()
    for f in mods:
        out.extend(check_path(real(f), policy, "module"))
        if f.endswith((".py", ".pyc")):
            pyc_dirs.add(os.path.join(os.path.dirname(f), "__pycache__"))
    for d in sorted(pyc_dirs):
        out.extend(_check_pycache(d, policy))
    return out


def _module_files():
    files = set()
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None)
        if isinstance(f, str) and f.startswith("/") and os.path.exists(f):
            files.add(f)
    return sorted(files)


def _check_entry(p, policy):
    out = []
    if not os.path.lexists(p):
        return check_creatable(os.path.abspath(p), policy, "sys_path")      # a zip that is not there yet
    out.extend(check_path(real(p), policy, "sys_path"))
    if os.path.isdir(p):
        try:
            for name in os.listdir(p):
                if name.endswith(".pth"):
                    out.append(finding(os.path.join(p, name), "sys_path", "pth_file"))
        except OSError as e:
            out.append(finding(p, "sys_path", "unreadable", error=str(e)))
    return out


def _check_pycache(d, policy):
    if not os.path.lexists(d):
        return []
    out = check_path(real(d), policy, "pycache")
    try:
        for name in os.listdir(d):
            out.extend(check_path(os.path.join(real(d), name), policy, "pycache"))
    except OSError as e:
        out.append(finding(d, "pycache", "unreadable", error=str(e)))
    return out


def check_native_modules(policy, *, exe=None, modules=None):
    """(3) the interpreter binary and every loaded extension module, by static load-command inspection."""
    out = []
    exe = sys.executable if exe is None else exe
    out.extend(verify_image(real(exe), policy, check="interpreter_library"))
    mods = _module_files() if modules is None else list(modules)
    for f in mods:
        if f.endswith((".so", ".dylib", ".pyd")):
            out.extend(verify_image(real(f), policy, check="extension_library", exe=real(exe)))
    return out


def check_git(policy, *, git, exec_path=None):
    """(4) the recorded git binary + libraries, and the recorded exec-path tree (never discovered by running git)."""
    out = []
    if not git:
        return [finding("<git>", "git", "not_recorded")]
    out.extend(verify_image(real(git), policy, check="git"))
    if exec_path:
        out.extend(check_path(real(exec_path), policy, "git_exec_path"))
        seen = set()
        try:
            names = sorted(os.listdir(exec_path))
        except OSError as e:
            return out + [finding(exec_path, "git_exec_path", "unreadable", error=str(e))]
        for name in names[:2000]:
            p = os.path.join(real(exec_path), name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            out.extend(check_path(p, policy, "git_exec_path"))
            if stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) not in seen and st.st_mode & 0o111:
                seen.add((st.st_dev, st.st_ino))
                out.extend(verify_image(p, policy, check="git"))
    return out


def check_lima(policy, *, limactl=None, share=None, home=None, instance_config=None):
    """(6) `limactl`, `share/lima`, the Lima home chain, and the instance config (`mounts: []`, no TCP port forward;
    line-based: the standard library has no YAML reader)."""
    out = []
    if limactl:
        out.extend(verify_image(real(limactl), policy, check="lima"))
    for p in (share, home):
        if p:
            out.extend(check_path(real(p), policy, "lima"))
    if instance_config:
        out.extend(check_path(real(instance_config), policy, "lima"))
        try:
            with open(instance_config, "r", encoding="utf-8") as f:
                text = f.read(1 << 20)
        except (OSError, UnicodeDecodeError) as e:
            return out + [finding(instance_config, "lima", "unreadable", error=str(e))]
        lines = [ln.split("#", 1)[0].strip() for ln in text.splitlines()]
        if "mounts: []" not in lines:
            out.append(finding(instance_config, "lima", "mounts_not_empty"))
        if any(ln.lstrip("- ").startswith(("hostPort:", "guestPort:", "guestPortRange:", "hostPortRange:")) for ln in lines):
            out.append(finding(instance_config, "lima", "tcp_port_forward"))
    return out


def check_paths(policy, paths):
    """(7) named paths whose chain must be clean (Docker socket parents, runs root, node state dir, image
    provenance files, the repository `.git`): `{label: path}`."""
    out = []
    for label, p in sorted(paths.items()):
        out.extend(check_path(real(p) if os.path.lexists(p) else p, policy, label))
    return out


def second_stage(policy, *, interpreter, git=None, git_exec_path=None, env=None, paths=None, lima=None,
                 executable=None, modules=None, sys_paths=None, prefixes=None, flags=None):
    """All of §5.3 (1)-(7) that are static; findings only (call `require` to refuse)."""
    out = check_environment(env)
    out.extend(check_python(policy, interpreter=interpreter, executable=executable, prefixes=prefixes,
                            paths=sys_paths, modules=modules, flags=flags))
    out.extend(check_native_modules(policy, exe=executable, modules=modules))
    out.extend(check_git(policy, git=git, exec_path=git_exec_path))
    if lima:
        out.extend(check_lima(policy, **lima))
    if paths:
        out.extend(check_paths(policy, paths))
    return out
