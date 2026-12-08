#!/usr/bin/env python3
"""Deterministic minimal Mach-O and ELF images for the closure suite (WF-008 T3).

These are NOT runnable programs: only the headers and load commands / program headers and the dynamic section that
`forgeworker.closure` reads, so no fixture can be executed by accident (there is no entry point, no code, no
`LC_MAIN`/`e_entry`). They are built from nothing, byte for byte the same on every run (the suite compares the
committed `*.bin` files with what this module builds), and the closure suite never executes any of them.

    python3 build.py write DIR     # (re)generate the committed fixtures into DIR
"""
import os
import struct
import sys

CPU_ARM64, CPU_X86_64 = 0x0100000C, 0x01000007
LC = {"load": 0xC, "weak": 0x80000018, "reexport": 0x8000001F, "upward": 0x80000023, "lazy": 0x20,
      "id": 0xD, "rpath": 0x8000001C}


def _pad(b, n=8):
    return b + b"\0" * (-len(b) % n)


def _dylib_cmd(kind, name, e):
    nm = _pad(name.encode() + b"\0", 8)
    body = struct.pack(e + "IIIII", LC[kind], 24 + len(nm), 24, 2, 0x10000) + struct.pack(e + "I", 0x10000) + nm
    return body


def _rpath_cmd(path, e):
    nm = _pad(path.encode() + b"\0", 8)
    return struct.pack(e + "III", LC["rpath"], 12 + len(nm), 12) + nm


def macho(deps=(), rpaths=(), cpu=CPU_ARM64, big=False, bits64=True, install_name=None, filetype=2):
    """A thin Mach-O: header + load commands only. `deps` = [(kind, name)]."""
    e = ">" if big else "<"
    cmds = b""
    if install_name:
        cmds += _dylib_cmd("id", install_name, e)
    for kind, name in deps:
        cmds += _dylib_cmd(kind, name, e)
    for rp in rpaths:
        cmds += _rpath_cmd(rp, e)
    n = len(deps) + len(rpaths) + (1 if install_name else 0)
    magic = 0xFEEDFACF if bits64 else 0xFEEDFACE
    hdr = struct.pack(e + "7I", magic, cpu, 0, filetype, n, len(cmds), 0)
    if bits64:
        hdr += struct.pack(e + "I", 0)
    return hdr + cmds


def fat(slices, wide=False):
    """A universal binary of already built thin slices (offsets 4 KiB aligned)."""
    rec = 32 if wide else 20
    off = 4096
    table, blob = b"", b""
    for s in slices:
        cpu = struct.unpack("<I", s[4:8])[0]
        table += (struct.pack(">IIQQII", cpu, 0, off, len(s), 12, 0) if wide
                  else struct.pack(">5I", cpu, 0, off, len(s), 12))
        blob += s + b"\0" * (-len(s) % 4096)
        off += len(s) + (-len(s) % 4096)
    head = struct.pack(">II", 0xCAFEBABF if wide else 0xCAFEBABE, len(slices)) + table
    return head + b"\0" * (4096 - len(head)) + blob


def elf(needed=(), runpath=(), rpath=(), interp=None, bits=64, big=False, machine=62):
    """A minimal ET_DYN with PT_LOAD(whole file) + PT_DYNAMIC (+ PT_INTERP)."""
    e = ">" if big else "<"
    is64 = bits == 64
    ehsize, phsize = (64, 56) if is64 else (52, 32)
    nph = 2 + (1 if interp else 0)
    interp_b = (interp.encode() + b"\0") if interp else b""
    strtab = b"\0"
    idx = {}

    def add(s):
        nonlocal strtab
        idx[s] = len(strtab)
        strtab += s.encode() + b"\0"
        return idx[s]
    n_off = [add(n) for n in needed]
    rp = add(":".join(rpath)) if rpath else None
    rn = add(":".join(runpath)) if runpath else None
    off_interp = ehsize + nph * phsize
    off_str = off_interp + len(interp_b)
    off_dyn = off_str + len(strtab)
    off_dyn += -off_dyn % 8
    base = 0x400000
    tags = [(1, o) for o in n_off]
    if rp is not None:
        tags.append((15, rp))
    if rn is not None:
        tags.append((29, rn))
    tags += [(5, base + off_str), (10, len(strtab)), (0, 0)]
    dyn = b"".join(struct.pack(e + ("qQ" if is64 else "iI"), t, v) for t, v in tags)
    total = off_dyn + len(dyn)
    ident = b"\x7fELF" + bytes([2 if is64 else 1, 2 if big else 1, 1, 0]) + b"\0" * 8
    if is64:
        eh = ident + struct.pack(e + "HHIQQQIHHHHHH", 3, machine, 1, 0, ehsize, 0, 0, ehsize, phsize, nph, 0, 0, 0)
    else:
        eh = ident + struct.pack(e + "HHIIIIIHHHHHH", 3, machine, 1, 0, ehsize, 0, 0, ehsize, phsize, nph, 0, 0, 0)

    def ph(ptype, off, size, flags=4):
        if is64:
            return struct.pack(e + "IIQQQQQQ", ptype, flags, off, base + off, base + off, size, size, 8)
        return struct.pack(e + "IIIIIIII", ptype, off, base + off, base + off, size, size, flags, 8)
    phs = ph(1, 0, total) + ph(2, off_dyn, len(dyn))
    if interp:
        phs += ph(3, off_interp, len(interp_b))
    body = eh + phs + interp_b + strtab
    body += b"\0" * (off_dyn - len(body))
    return body + dyn


FIXTURES = {
    "macho-arm64-rpath.bin": lambda: macho(
        deps=[("load", "/usr/lib/libSystem.B.dylib"), ("load", "@rpath/libwf.dylib"), ("weak", "@loader_path/../lib/libweak.dylib")],
        rpaths=["@executable_path/../lib", "@loader_path"], install_name="@rpath/libfixture.dylib"),
    "macho-fat.bin": lambda: fat([macho(deps=[("load", "/usr/lib/libSystem.B.dylib")]),
                                  macho(deps=[("load", "@rpath/libx86.dylib")], rpaths=["@loader_path/x86"],
                                        cpu=CPU_X86_64)]),
    "elf64-runpath.bin": lambda: elf(needed=["libc.so.6", "libwf.so.1"], runpath=["$ORIGIN/../lib"],
                                     interp="/lib64/ld-linux-x86-64.so.2"),
    "elf32-rpath-be.bin": lambda: elf(needed=["libold.so"], rpath=["/opt/wf/lib", "$ORIGIN"], bits=32, big=True, machine=8),
}


def write_all(directory):
    os.makedirs(directory, exist_ok=True)
    for name, fn in FIXTURES.items():
        with open(os.path.join(directory, name), "wb") as f:
            f.write(fn())


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "write":
        write_all(sys.argv[2])
    else:
        sys.exit(__doc__)
