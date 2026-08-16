#!/usr/bin/env python3
"""find_amsi_globals.py -- locate the CLR's AMSI initialisation function and the
four globals it owns, reporting the RVA of each.

Targeted (not general): it looks for the single function in clr.dll that

  * resolves BOTH AmsiInitialize and AmsiScanBuffer via GetProcAddress and stores
    each returned pointer to a global,
  * passes the address of a global (well, a local that it then publishes) as the
    HAMSICONTEXT* out-parameter to AmsiInitialize and stores the resulting
    context pointer to a global,
  * sets a one-shot "AMSI initialised" flag global once done.

All four live in that one function. Output is the RVA of:

    AmsiInitialize  fn-pointer global
    AmsiScanBuffer  fn-pointer global
    HAMSICONTEXT*   context-pointer global
    init flag       global

Requires: pip install pefile capstone   (x64 image)

    python find_amsi_globals.py <clr.dll>
    python find_amsi_globals.py <clr.dll> --base 0x7ffab1230000

Pass --base with the module's live load address (from a debugger / process
tooling) to also print each global's runtime VA; ASLR relocates the module, so
those differ from the preferred-base VAs.
"""
import argparse
import os
import sys

import pefile
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from capstone.x86 import (
    X86_REG_RIP, X86_REG_RAX, X86_REG_RCX, X86_OP_MEM, X86_OP_REG, X86_OP_IMM,
)

INIT_API = "AmsiInitialize"
SCAN_API = "AmsiScanBuffer"
COND_JUMPS = {
    "je", "jne", "jz", "jnz", "js", "jns", "jo", "jno", "jp", "jnp",
    "jb", "jbe", "jc", "jnc", "ja", "jae", "jl", "jle", "jg", "jge",
}
TERMINATORS = {"ret", "retf", "int3"}

# --- PE header constants ---
PE32PLUS_MAGIC = 0x20B          # IMAGE_OPTIONAL_HEADER64.Magic (x64)
IMAGE_SCN_MEM_WRITE = 0x80000000  # writable-section characteristic

# --- x64 encoding constants for the `lea reg,[rip+disp32]` byte scan ---
# Matching REX.W? 8D /r  ModR/M(mod=00, rm=101)  disp32
REX_W_PREFIXES = (0x48, 0x49, 0x4C, 0x4D)  # REX with W set: W, WB, WR, WRB
OPCODE_LEA = 0x8D                          # LEA r64, m
MODRM_MOD_RM_MASK = 0xC7                    # isolate mod(2) + rm(3) of ModR/M
MODRM_RIP_DISP32 = 0x05                     # mod=00, rm=101 -> [rip+disp32]
LEA_RIP_INSN_LEN = 7                        # REX(1)+opcode(1)+modrm(1)+disp32(4)


class Pe:
    def __init__(self, path):
        self.pe = pefile.PE(path, fast_load=True)
        self.pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        if self.pe.OPTIONAL_HEADER.Magic != PE32PLUS_MAGIC:
            sys.exit("this script handles x64 (PE32+) images only")
        self.base = self.pe.OPTIONAL_HEADER.ImageBase
        self.data = self.pe.__data__
        self.text = next(s for s in self.pe.sections
                         if s.Name.rstrip(b"\x00") == b".text")
        self.text_va = self.text.VirtualAddress
        self.text_bytes = self.text.get_data()
        self.md = Cs(CS_ARCH_X86, CS_MODE_64)
        self.md.detail = True
        self.gpa_slots = self._getprocaddress_slots()
        self.live_base = None       # optional live load address for runtime VAs

    def _getprocaddress_slots(self):
        slots = set()
        for imp in getattr(self.pe, "DIRECTORY_ENTRY_IMPORT", []) or []:
            for f in imp.imports:
                if f.name == b"GetProcAddress" and f.address:
                    slots.add(f.address - self.base)
        return slots

    def str_rva(self, s):
        off = self.data.find(s.encode() + b"\x00")
        return None if off < 0 else self.pe.get_rva_from_offset(off)

    def section_of(self, rva):
        for s in self.pe.sections:
            span = max(s.Misc_VirtualSize, s.SizeOfRawData)
            if s.VirtualAddress <= rva < s.VirtualAddress + span:
                return s
        return None

    def is_writable(self, rva):
        s = self.section_of(rva)
        return bool(s and (s.Characteristics & IMAGE_SCN_MEM_WRITE))

    def loc(self, rva):
        s = self.section_of(rva)
        sec = s.Name.rstrip(b"\x00").decode(errors="replace") if s else "?"
        try:
            off = self.pe.get_offset_from_rva(rva)
            off_s = f"file 0x{off:X}"
        except Exception:
            off_s = "file n/a"
        live = f", live VA 0x{self.live_base + rva:X}" if self.live_base is not None else ""
        return f"RVA 0x{rva:08X}  (VA 0x{self.base + rva:X}{live}, {off_s}, {sec})"

    def disasm_range(self, start_rva, end_rva):
        off = start_rva - self.text_va
        n = end_rva - start_rva
        return list(self.md.disasm(self.text_bytes[off:off + n],
                                   self.base + start_rva))


def rip_mem_rva(pe, insn, op):
    """RVA a rip-relative memory operand points at, else None."""
    if op.type != X86_OP_MEM or op.mem.base != X86_REG_RIP or op.mem.index != 0:
        return None
    return insn.address + insn.size + op.mem.disp - pe.base


def find_lea_to_string(pe, str_rva):
    """RVA of a `lea reg,[rip+disp32]` in .text whose target == str_rva."""
    code, cbase = pe.text_bytes, pe.text_va
    for i in range(len(code) - LEA_RIP_INSN_LEN):
        if (code[i] in REX_W_PREFIXES and code[i + 1] == OPCODE_LEA
                and (code[i + 2] & MODRM_MOD_RM_MASK) == MODRM_RIP_DISP32):
            disp = int.from_bytes(code[i + 3:i + 7], "little", signed=True)
            if cbase + i + LEA_RIP_INSN_LEN + disp == str_rva:
                return cbase + i
    return None


def resolve_ptr_global(pe, lea_rva):
    """From a string-load site, walk to `call [GetProcAddress]` then the
    following `mov [rip],rax`. Return (ptr_rva, call_rva, store_rva)."""
    insns = pe.disasm_range(lea_rva, lea_rva + 0x80)
    call_rva = None
    for k, insn in enumerate(insns):
        if insn.mnemonic == "call" and insn.operands:
            t = rip_mem_rva(pe, insn, insn.operands[0])
            if t in pe.gpa_slots:
                call_rva = insn.address - pe.base
                for insn2 in insns[k + 1:k + 6]:
                    if (insn2.mnemonic == "mov" and len(insn2.operands) == 2
                            and insn2.operands[1].type == X86_OP_REG
                            and insn2.operands[1].reg == X86_REG_RAX):
                        g = rip_mem_rva(pe, insn2, insn2.operands[0])
                        if g is not None and pe.is_writable(g):
                            return g, call_rva, insn2.address - pe.base
                break
    return None, call_rva, None


def function_body(pe, anchor_rvas):
    """Disassemble the function containing the AMSI resolver.

    x86 is largely self-synchronising, so we search a small window of start
    offsets for one whose linear decode lands exactly on every anchor site
    (the lea/call/store RVAs we already trust); that guarantees the bytes
    around them are aligned. We then trim to the enclosing function: from the
    last ret/int3 before the first anchor, to the first ret after the last."""
    first = min(anchor_rvas)
    last = max(anchor_rvas)
    end = last + 0x40
    want = set(anchor_rvas)
    for start in range(first - 0x120, first - 0x08):
        insns = pe.disasm_range(start, end)
        addrs = {i.address - pe.base for i in insns}
        if want <= addrs:
            # entry = instruction after the last terminator preceding `first`
            entry_idx = 0
            for idx, insn in enumerate(insns):
                if insn.address - pe.base >= first:
                    break
                if insn.mnemonic in TERMINATORS:
                    entry_idx = idx + 1
            insns = insns[entry_idx:]
            # extend to the first ret at/after the last anchor
            tail = pe.disasm_range(last, last + 0x120)
            for insn in tail:
                if insn.address - pe.base <= (insns[-1].address - pe.base):
                    continue
                insns.append(insn)
                if insn.mnemonic == "ret":
                    break
            return insns
    return None


def find_flag(pe, insns, exclude):
    """Global that is both compared/tested with a branch AND set to a non-zero
    immediate -- the one-shot init flag."""
    tested = {}
    for k, insn in enumerate(insns):
        if insn.mnemonic in ("cmp", "test"):
            for op in insn.operands:
                g = rip_mem_rva(pe, insn, op)
                if g is None or not pe.is_writable(g) or g in exclude:
                    continue
                for nxt in insns[k + 1:k + 5]:
                    if nxt.mnemonic in COND_JUMPS:
                        tested.setdefault(g, insn.address - pe.base)
                        break
    setters = {}
    for insn in insns:
        if insn.mnemonic == "mov" and len(insn.operands) == 2:
            dst, src = insn.operands
            if src.type == X86_OP_IMM and src.imm != 0:
                g = rip_mem_rva(pe, insn, dst)
                if g is not None and pe.is_writable(g) and g not in exclude:
                    setters.setdefault(g, insn.address - pe.base)
    for g in tested:
        if g in setters:
            return g, tested[g], setters[g]
    return None, None, None


def find_context(pe, insns, exclude):
    """Writable pointer-sized global that is both read and written (store from
    rcx/rax), excluding the fn-pointer globals -- the published HAMSICONTEXT*."""
    read, written = {}, {}
    for insn in insns:
        if insn.mnemonic != "mov" or len(insn.operands) != 2:
            continue
        dst, src = insn.operands
        # store: mov [rip], rax/rcx
        if src.type == X86_OP_REG and src.reg in (X86_REG_RAX, X86_REG_RCX):
            g = rip_mem_rva(pe, insn, dst)
            if g is not None and pe.is_writable(g):
                written.setdefault(g, insn.address - pe.base)
        # load: mov reg, [rip]
        if dst.type == X86_OP_REG:
            g = rip_mem_rva(pe, insn, src)
            if g is not None and pe.is_writable(g):
                read.setdefault(g, insn.address - pe.base)
    cands = [g for g in written if g in read and g not in exclude]
    if not cands:
        return None, None
    # prefer the one clustered with the fn-pointer globals
    cands.sort(key=lambda g: min(abs(g - e) for e in exclude) if exclude else g)
    g = cands[0]
    return g, written[g]


def main():
    ap = argparse.ArgumentParser(description="Locate CLR AMSI globals.")
    ap.add_argument("pe_path")
    ap.add_argument("--base", type=lambda x: int(x, 0), default=None,
                    help="live load address of the module (hex ok); also print "
                         "runtime VAs relative to it")
    args = ap.parse_args()

    pe = Pe(args.pe_path)
    pe.live_base = args.base
    print(f"image: {args.pe_path}")
    print(f"base 0x{pe.base:X}, GetProcAddress IAT "
          f"{[hex(s) for s in pe.gpa_slots] or 'none'}")
    if pe.live_base is not None:
        delta = pe.live_base - pe.base
        sign = "+" if delta >= 0 else "-"
        print(f"live base 0x{pe.live_base:X}  (ASLR slide {sign}0x{abs(delta):X})")

    init_str = pe.str_rva(INIT_API)
    scan_str = pe.str_rva(SCAN_API)
    if init_str is None or scan_str is None:
        sys.exit("AmsiInitialize / AmsiScanBuffer strings not found")

    init_lea = find_lea_to_string(pe, init_str)
    scan_lea = find_lea_to_string(pe, scan_str)
    if init_lea is None or scan_lea is None:
        sys.exit("no code references the AMSI strings")

    init_ptr, init_call, init_store = resolve_ptr_global(pe, init_lea)
    scan_ptr, scan_call, scan_store = resolve_ptr_global(pe, scan_lea)
    if init_ptr is None or scan_ptr is None:
        sys.exit("could not resolve the fn-pointer globals")

    anchors = [init_lea, init_call, init_store, scan_lea, scan_call, scan_store]
    insns = function_body(pe, anchors)
    if insns is None:
        sys.exit("could not align/bound the enclosing function")
    entry = insns[0].address - pe.base

    fnptrs = {init_ptr, scan_ptr}
    flag, flag_test, flag_set = find_flag(pe, insns, exclude=fnptrs)
    ctx, ctx_store = find_context(pe, insns, exclude=fnptrs | ({flag} if flag else set()))

    print(f"\nfunction entry   {pe.loc(entry)}")
    print(f"  spans 0x{entry:X}..0x{insns[-1].address - pe.base:X}, "
          f"{len(insns)} instructions\n")

    print(f"AmsiInitialize ptr  {pe.loc(init_ptr)}")
    print(f"    resolved 0x{init_call:X} -> stored 0x{init_store:X}")
    print(f"AmsiScanBuffer ptr  {pe.loc(scan_ptr)}")
    print(f"    resolved 0x{scan_call:X} -> stored 0x{scan_store:X}")
    if ctx is not None:
        print(f"HAMSICONTEXT* ptr   {pe.loc(ctx)}")
        print(f"    published 0x{ctx_store:X}")
    else:
        print("HAMSICONTEXT* ptr   <not found>")
    if flag is not None:
        print(f"init flag           {pe.loc(flag)}")
        print(f"    tested 0x{flag_test:X}, set 0x{flag_set:X}")
    else:
        print("init flag           <not found>")

    ok = all(x is not None for x in (init_ptr, scan_ptr, ctx, flag))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
