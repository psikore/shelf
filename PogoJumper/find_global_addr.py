#!/usr/bin/env python3
"""Locate the global that holds a runtime-resolved function pointer inside a PE.

Many modules resolve a function via GetProcAddress at runtime and stash the
result in a global variable. There is no header that records where that global
lives, so a disassembler (IDA et al.) finds it from the code. This reproduces
that: find the `"Name"` string, the `lea reg,[rip->string]` that loads it, then
the following `call [GetProcAddress]` + `mov [rip->global], rax`. The store's
target is the global's RVA.

Written for clr.dll's AMSI pointers (AmsiInitialize, AmsiScanBuffer, ...) but
works for any GetProcAddress-resolved x64 global.

    python find_global_addr.py <pe-path> [symbol ...] [--base 0x7ff...]

Defaults to the AMSI symbol set when none are given. Pass --base with the live
load address of the module (as reported by the debugger / process tooling) to
also print the runtime VA of each global and of the .data section start; ASLR
relocates the module, so those live VAs differ from the preferred-base ones.
"""
import argparse
import sys
import pefile
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from capstone.x86 import X86_REG_RIP, X86_OP_REG, X86_OP_MEM, X86_REG_RAX

DEFAULT_SYMBOLS = [
    "AmsiInitialize", "AmsiUninitialize", "AmsiOpenSession",
    "AmsiCloseSession", "AmsiScanBuffer", "AmsiScanString",
]

# --- PE header constants ---
PE32PLUS_MAGIC = 0x20B          # IMAGE_OPTIONAL_HEADER64.Magic (x64)

# --- x64 encoding constants for the `lea reg,[rip+disp32]` byte scan ---
# Matching REX.W? 8D /r  ModR/M(mod=00, rm=101)  disp32
REX_W_PREFIXES = (0x48, 0x49, 0x4C, 0x4D)  # REX with W set: W, WB, WR, WRB
OPCODE_LEA = 0x8D                          # LEA r64, m
MODRM_MOD_RM_MASK = 0xC7                    # isolate mod(2) + rm(3) of ModR/M
MODRM_RIP_DISP32 = 0x05                     # mod=00, rm=101 -> [rip+disp32]
LEA_RIP_INSN_LEN = 7                        # REX(1)+opcode(1)+modrm(1)+disp32(4)


def rip_target(insn):
    """Absolute RVA a RIP-relative memory operand points at, or None."""
    for op in insn.operands:
        if op.type == X86_OP_MEM and op.mem.base == X86_REG_RIP:
            return insn.address + insn.size + op.mem.disp
    return None


def section_name(pe, rva):
    for s in pe.sections:
        span = max(s.Misc_VirtualSize, s.SizeOfRawData)
        if s.VirtualAddress <= rva < s.VirtualAddress + span:
            return s.Name.rstrip(b"\x00").decode(errors="replace")
    return "<none>"


def getprocaddress_slots(pe):
    """RVAs of the IAT slots that hold GetProcAddress, so we can confirm calls."""
    base = pe.OPTIONAL_HEADER.ImageBase
    slots = set()
    if hasattr(pe, "DIRECTORY_ENTRY_IMPORT"):
        for imp in pe.DIRECTORY_ENTRY_IMPORT:
            for f in imp.imports:
                if f.name == b"GetProcAddress":
                    slots.add(f.address - base)  # f.address is a VA
    return slots


def find_string_lea_sites(code, code_rva, str_rva):
    """RVAs of every `lea reg,[rip+disp32]` whose target is str_rva.

    Byte-scan the encoding directly (REX 8D modrm(mod=00,rm=101) disp32) instead
    of trusting a linear disassembly to stay aligned across a huge .text.
    """
    sites = []
    for i in range(len(code) - LEA_RIP_INSN_LEN):
        if (code[i] in REX_W_PREFIXES and code[i + 1] == OPCODE_LEA
                and (code[i + 2] & MODRM_MOD_RM_MASK) == MODRM_RIP_DISP32):
            disp = int.from_bytes(code[i + 3:i + 7], "little", signed=True)
            insn_rva = code_rva + i
            if insn_rva + LEA_RIP_INSN_LEN + disp == str_rva:
                sites.append(insn_rva)
    return sites


def resolve_global(pe, md, code, code_rva, gpa_slots, site):
    """Disassemble forward from a string-load site to the `mov [rip], rax` store."""
    off = site - code_rva
    saw_gpa = False
    for insn in md.disasm(code[off:off + 128], site):
        t = rip_target(insn)
        if t is not None and t in gpa_slots and insn.mnemonic == "call":
            saw_gpa = True
        if insn.mnemonic == "mov":
            ops = insn.operands
            if (len(ops) == 2
                    and ops[0].type == X86_OP_MEM and ops[0].mem.base == X86_REG_RIP
                    and ops[1].type == X86_OP_REG and ops[1].reg == X86_REG_RAX):
                g = insn.address + insn.size + ops[0].mem.disp
                return g, saw_gpa
        if insn.mnemonic in ("ret", "jmp"):
            break
    return None, saw_gpa


def find_symbol(pe, md, code, code_rva, gpa_slots, name, live_base=None):
    pref_base = pe.OPTIONAL_HEADER.ImageBase
    foff = pe.__data__.find(name.encode() + b"\x00")
    if foff == -1:
        print(f"{name}: string not found")
        return
    str_rva = pe.get_rva_from_offset(foff)
    sites = find_string_lea_sites(code, code_rva, str_rva)
    if not sites:
        print(f"{name}: string at rva 0x{str_rva:X} but no code references it")
        return

    for site in sites:
        g, saw_gpa = resolve_global(pe, md, code, code_rva, gpa_slots, site)
        if g is None:
            print(f"{name}: lea @ 0x{site:X} but no rax store found")
            continue
        warn = "" if saw_gpa else "  (no GetProcAddress call before store!)"
        live = f"  live VA 0x{live_base + g:X}" if live_base is not None else ""
        print(f"{name:16} global rva 0x{g:08X}  "
              f"pref VA 0x{pref_base + g:X}{live}  file 0x{pe.get_offset_from_rva(g):X}  "
              f"[{section_name(pe, g)}]  (lea @ 0x{site:X}){warn}")


def main():
    ap = argparse.ArgumentParser(
        description="Locate GetProcAddress-resolved globals in an x64 PE.")
    ap.add_argument("pe_path", help="path to the target module")
    ap.add_argument("symbols", nargs="*",
                    help="exported names to resolve (default: the AMSI set)")
    ap.add_argument("--base", type=lambda x: int(x, 0), default=None,
                    help="live load address of the module (hex ok, e.g. 0x7ffab1230000); "
                         "prints runtime VAs relative to it")
    args = ap.parse_args()

    path = args.pe_path
    symbols = args.symbols or DEFAULT_SYMBOLS
    live_base = args.base

    pe = pefile.PE(path, fast_load=True)
    pe.parse_data_directories()
    if pe.OPTIONAL_HEADER.Magic != PE32PLUS_MAGIC:
        print("This script handles x64 (PE32+) images only.")
        sys.exit(2)

    pref_base = pe.OPTIONAL_HEADER.ImageBase
    text = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    code, code_rva = text.get_data(), text.VirtualAddress
    gpa_slots = getprocaddress_slots(pe)

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    print(f"image: {path}")
    print(f"preferred ImageBase: 0x{pref_base:X}")
    if live_base is not None:
        delta = live_base - pref_base
        sign = "+" if delta >= 0 else "-"
        print(f"live base:           0x{live_base:X}  (ASLR slide {sign}0x{abs(delta):X})")
    print(f"GetProcAddress IAT slot(s): {[hex(s) for s in gpa_slots] or 'none (static import absent)'}")

    data = next((s for s in pe.sections if s.Name.rstrip(b"\x00") == b".data"), None)
    if data is not None:
        d_rva = data.VirtualAddress
        line = f".data start: rva 0x{d_rva:08X}  pref VA 0x{pref_base + d_rva:X}"
        if live_base is not None:
            line += f"  live VA 0x{live_base + d_rva:X}"
        print(line)
    print()

    for name in symbols:
        find_symbol(pe, md, code, code_rva, gpa_slots, name, live_base)


if __name__ == "__main__":
    main()
