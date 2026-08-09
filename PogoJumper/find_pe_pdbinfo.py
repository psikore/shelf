#!/usr/bin/env python3
"""Extract the CodeView PDB identity (GUID + Age + PdbFileName) from a PE on disk.

This is the key the Microsoft symbol server uses to serve the *PDB* (symbols) -
which, contrary to a common assumption, is NOT keyed by TimeDateStamp/SizeOfImage
(those key the binary). The symbol-server path is:

    <pdbname>/<GUID><Age>/<pdbname>

where GUID is the 32-hex-digit CodeView signature (no dashes) and Age is hex.

Parses the debug directory manually (dependency-free), handling the modern RSDS
(PDB 7.0) format and the legacy NB10 (PDB 2.0) format.

    python find_pe_pdbinfo.py <pe-path> [<pe-path> ...]
"""
import os
import sys
import struct

IMAGE_DIRECTORY_ENTRY_DEBUG = 6
IMAGE_DEBUG_TYPE_CODEVIEW = 2
DEBUG_DIR_ENTRY_SIZE = 28


def _u16(d, o): return struct.unpack_from("<H", d, o)[0]
def _u32(d, o): return struct.unpack_from("<I", d, o)[0]


def _cstring(d, o):
    end = d.index(b"\0", o)
    return d[o:end].decode(errors="replace")


def _sections(data, opt, size_opt, nsec):
    """(VirtualAddress, VirtualSize, SizeOfRawData, PointerToRawData) per section."""
    table = opt + size_opt
    out = []
    for i in range(nsec):
        o = table + i * 40
        out.append((
            _u32(data, o + 12),  # VirtualAddress
            _u32(data, o + 8),   # VirtualSize
            _u32(data, o + 16),  # SizeOfRawData
            _u32(data, o + 20),  # PointerToRawData
        ))
    return out


def _rva_to_off(sections, rva):
    for va, vsize, rawsize, praw in sections:
        span = max(vsize, rawsize)
        if va <= rva < va + span:
            return praw + (rva - va)
    return None


def pe_pdb_info(path):
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError("not a MZ/PE image")
    pe_off = _u32(data, 0x3C)
    if data[pe_off:pe_off + 4] != b"PE\0\0":
        raise ValueError("bad PE signature")

    file_hdr = pe_off + 4
    nsec = _u16(data, file_hdr + 2)
    size_opt = _u16(data, file_hdr + 16)
    opt = file_hdr + 20
    magic = _u16(data, opt)
    if magic not in (0x10B, 0x20B):
        raise ValueError(f"unexpected optional header magic 0x{magic:X}")

    # Data directory + NumberOfRvaAndSizes live at different offsets per bitness.
    if magic == 0x20B:  # PE32+
        num_rva = _u32(data, opt + 108)
        data_dir = opt + 112
    else:               # PE32
        num_rva = _u32(data, opt + 92)
        data_dir = opt + 96

    if num_rva <= IMAGE_DIRECTORY_ENTRY_DEBUG:
        raise ValueError("no debug data directory")
    dbg = data_dir + IMAGE_DIRECTORY_ENTRY_DEBUG * 8
    dbg_rva = _u32(data, dbg)
    dbg_size = _u32(data, dbg + 4)
    if dbg_rva == 0 or dbg_size == 0:
        raise ValueError("image has no debug directory")

    sections = _sections(data, opt, size_opt, nsec)
    dbg_off = _rva_to_off(sections, dbg_rva)
    if dbg_off is None:
        raise ValueError("debug directory RVA not in any section")

    for i in range(dbg_size // DEBUG_DIR_ENTRY_SIZE):
        e = dbg_off + i * DEBUG_DIR_ENTRY_SIZE
        dtype = _u32(data, e + 12)
        if dtype != IMAGE_DEBUG_TYPE_CODEVIEW:
            continue
        addr_rva = _u32(data, e + 20)   # AddressOfRawData
        ptr_raw = _u32(data, e + 24)    # PointerToRawData
        cv = ptr_raw if ptr_raw else _rva_to_off(sections, addr_rva)
        if cv is None:
            continue

        sig = data[cv:cv + 4]
        if sig == b"RSDS":              # CV_INFO_PDB70 (modern)
            g = data[cv + 4:cv + 20]    # 16-byte GUID
            d1 = struct.unpack_from("<I", g, 0)[0]
            d2 = struct.unpack_from("<H", g, 4)[0]
            d3 = struct.unpack_from("<H", g, 6)[0]
            d4 = g[8:16]
            guid = f"{d1:08X}{d2:04X}{d3:04X}{d4.hex().upper()}"
            age = _u32(data, cv + 20)
            pdb = _cstring(data, cv + 24)
            return {"format": "RSDS", "guid": guid, "age": age,
                    "pdb": os.path.basename(pdb.replace("\\", "/")),
                    "symkey": f"{guid}{age:X}"}
        if sig == b"NB10":             # CV_INFO_PDB20 (legacy: timestamp+age)
            ts = _u32(data, cv + 8)
            age = _u32(data, cv + 12)
            pdb = _cstring(data, cv + 16)
            return {"format": "NB10", "guid": f"{ts:08X}", "age": age,
                    "pdb": os.path.basename(pdb.replace("\\", "/")),
                    "symkey": f"{ts:08X}{age:X}"}

    raise ValueError("no CodeView (RSDS/NB10) debug entry found")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    rc = 0
    for path in sys.argv[1:]:
        try:
            info = pe_pdb_info(path)
            print(f"{path}")
            print(f"  PdbFileName: {info['pdb']}")
            print(f"  GUID: {info['guid']}   Age: {info['age']}   ({info['format']})")
            print(f"  SymbolKey: {info['symkey']}")
        except Exception as ex:
            print(f"{path}\n  error: {ex}")
            rc = 2
    sys.exit(rc)


if __name__ == "__main__":
    main()
