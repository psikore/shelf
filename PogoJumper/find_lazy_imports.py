#!/usr/bin/env python3
"""
find_lazy_imports.py -- locate "lazy import resolution" functions in a PE.

Pattern being matched (one-time initialisation / delay-resolve idiom):

    if (g_initialised == 0) {            <-- read of a global in a writable
        g_pfn1 = GetProcAddress(...);         section, followed by a Jcc
        g_pfn2 = GetProcAddress(...);    <-- >=2 calls to GetProcAddress whose
        g_initialised = 1;                   return value is stored to globals
    }                                   <-- store of a non-zero imm to the flag
    g_pfn1(...);                        <-- indirect calls through those
    g_pfn2(...);                            same globals

Reports the RVA (and raw file offset) of the flag global and of each
function-pointer global.

Usage:
    python3 find_lazy_imports.py target.dll
    python3 find_lazy_imports.py target.dll --min-ptrs 2 --verbose
    python3 find_lazy_imports.py --self-test
"""

import argparse
import struct
import sys
from collections import OrderedDict

try:
    import pefile
except ImportError:
    pefile = None

from capstone import (
    Cs, CS_ARCH_X86, CS_MODE_32, CS_MODE_64, CS_OP_MEM, CS_OP_IMM, CS_OP_REG,
)
from capstone.x86 import X86_REG_RIP, X86_REG_RAX, X86_REG_EAX, X86_OP_MEM

# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------
BRANCH_WINDOW = 6        # insns after a global read in which we accept a Jcc
STORE_WINDOW = 8         # insns after a GetProcAddress call to find the store
MAX_FUNC_INSNS = 8000    # runaway guard for the function walker
RESOLVER_NAMES = {"GetProcAddress"}

TERMINATORS = {"ret", "retf", "iret", "iretd", "iretq", "ud2", "hlt"}
COND_JUMPS = {
    "je", "jne", "jz", "jnz", "js", "jns", "jo", "jno", "jp", "jnp", "jpe",
    "jpo", "jb", "jbe", "jc", "jnc", "ja", "jae", "jl", "jle", "jg", "jge",
    "jnb", "jnbe", "jna", "jnae", "jnl", "jnle", "jng", "jnge", "jecxz",
    "jrcxz", "loop", "loope", "loopne",
}


# ---------------------------------------------------------------------------
# Image abstraction -- PEImage for real files, SyntheticImage for --self-test
# ---------------------------------------------------------------------------
class Region:
    __slots__ = ("name", "rva", "size", "data", "exec_", "write", "raw")

    def __init__(self, name, rva, size, data, exec_, write, raw):
        self.name = name
        self.rva = rva
        self.size = size
        self.data = data
        self.exec_ = exec_
        self.write = write
        self.raw = raw          # file offset of region start (None if not mapped)


class Image:
    """Everything the analyser needs to know about the binary."""

    def __init__(self, image_base, bits, regions, imports):
        self.image_base = image_base
        self.bits = bits
        self.regions = regions
        self.imports = imports          # {iat_rva: (dll, api_name)}
        self.md = Cs(CS_ARCH_X86, CS_MODE_64 if bits == 64 else CS_MODE_32)
        self.md.detail = True
        self.thunks = {}                # {thunk_rva: iat_rva}

    # -- address helpers ---------------------------------------------------
    def va_to_rva(self, va):
        return va - self.image_base

    def rva_to_va(self, rva):
        return rva + self.image_base

    def region_of(self, rva):
        for r in self.regions:
            if r.rva <= rva < r.rva + r.size:
                return r
        return None

    def read_rva(self, rva, length):
        r = self.region_of(rva)
        if r is None:
            return b""
        off = rva - r.rva
        return r.data[off:off + length]

    def is_exec_rva(self, rva):
        r = self.region_of(rva)
        return bool(r and r.exec_)

    def is_writable_rva(self, rva):
        r = self.region_of(rva)
        return bool(r and r.write and not r.exec_)

    def in_image(self, rva):
        return self.region_of(rva) is not None

    def rva_to_offset(self, rva):
        r = self.region_of(rva)
        if r is None or r.raw is None:
            return None
        delta = rva - r.rva
        if delta >= len(r.data):        # inside virtual (uninitialised) tail
            return None
        return r.raw + delta

    def cstring_at(self, rva, limit=128):
        data = self.read_rva(rva, limit)
        end = data.find(b"\x00")
        if end <= 0:
            return None
        s = data[:end]
        if not all(0x20 <= c < 0x7F for c in s):
            return None
        return s.decode("ascii")

    def code_regions(self):
        return [r for r in self.regions if r.exec_ and r.data]


class PEImage(Image):
    def __init__(self, path):
        if pefile is None:
            sys.exit("pefile is required: pip install pefile")
        pe = pefile.PE(path, fast_load=True)
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"],
        ])
        bits = 64 if pe.OPTIONAL_HEADER.Magic == 0x20B else 32

        regions = []
        for s in pe.sections:
            name = s.Name.rstrip(b"\x00").decode("latin-1")
            chars = s.Characteristics
            vsize = max(s.Misc_VirtualSize, s.SizeOfRawData)
            raw = s.get_data()
            # pad so virtual size lookups do not fall off the end
            regions.append(Region(
                name=name,
                rva=s.VirtualAddress,
                size=vsize,
                data=raw + b"\x00" * max(0, vsize - len(raw)),
                exec_=bool(chars & 0x20000000) or bool(chars & 0x00000020),
                write=bool(chars & 0x80000000),
                raw=s.PointerToRawData,
            ))

        imports = {}
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) or []:
            dll = (entry.dll or b"").decode("latin-1")
            for imp in entry.imports:
                if imp.address is None:
                    continue
                name = imp.name.decode("latin-1") if imp.name else f"#{imp.ordinal}"
                imports[imp.address - pe.OPTIONAL_HEADER.ImageBase] = (dll, name)

        super().__init__(pe.OPTIONAL_HEADER.ImageBase, bits, regions, imports)
        self.pe = pe

        self.entry_points = set()
        ep = pe.OPTIONAL_HEADER.AddressOfEntryPoint
        if ep:
            self.entry_points.add(ep)
        exp = getattr(pe, "DIRECTORY_ENTRY_EXPORT", None)
        if exp:
            for sym in exp.symbols:
                if sym.address:
                    self.entry_points.add(sym.address)


# ---------------------------------------------------------------------------
# Operand helpers
# ---------------------------------------------------------------------------
def mem_target_rva(image, insn, op):
    """RVA referenced by a memory operand, or None if it is not a static
    global reference (register-indexed, stack-relative, etc.)."""
    if op.type != X86_OP_MEM:
        return None
    m = op.mem
    if m.index != 0:
        return None
    if image.bits == 64:
        if m.base != X86_REG_RIP:
            return None
        # capstone gives disp relative to the end of the instruction
        return image.va_to_rva(insn.address + insn.size + m.disp)
    if m.base != 0 or m.segment != 0:
        return None
    return image.va_to_rva(m.disp)          # absolute VA in a 32-bit image


def global_mem_operands(image, insn):
    """Yield (operand_index, rva) for each static-global memory operand."""
    try:
        ops = insn.operands
    except Exception:
        return
    for i, op in enumerate(ops):
        rva = mem_target_rva(image, insn, op)
        if rva is not None and image.in_image(rva):
            yield i, rva


def call_target(image, insn):
    """Resolve a call/jmp to ('import', name) / ('direct', rva) / None."""
    if not insn.operands:
        return None
    op = insn.operands[0]
    if op.type == CS_OP_IMM:
        rva = image.va_to_rva(op.imm)
        if rva in image.thunks:
            iat = image.thunks[rva]
            if iat in image.imports:
                return ("import", image.imports[iat][1])
        return ("direct", rva)
    mem_rva = mem_target_rva(image, insn, op)
    if mem_rva is None:
        return None
    if mem_rva in image.imports:
        return ("import", image.imports[mem_rva][1])
    return ("indirect_global", mem_rva)


def stores_return_value(image, insn):
    """If insn is `mov [global], rax/eax`, return the global's RVA."""
    if insn.mnemonic != "mov" or len(insn.operands) != 2:
        return None
    dst, src = insn.operands
    if src.type != CS_OP_REG or src.reg not in (X86_REG_RAX, X86_REG_EAX):
        return None
    rva = mem_target_rva(image, insn, dst)
    if rva is None or not image.is_writable_rva(rva):
        return None
    return rva


def stores_nonzero_imm(image, insn):
    """If insn is `mov [global], <non-zero imm>`, return the global's RVA."""
    if insn.mnemonic != "mov" or len(insn.operands) != 2:
        return None
    dst, src = insn.operands
    if src.type != CS_OP_IMM or src.imm == 0:
        return None
    rva = mem_target_rva(image, insn, dst)
    if rva is None or not image.is_writable_rva(rva):
        return None
    return rva


def reads_global_for_test(image, insn):
    """If insn tests/loads a writable global (the candidate flag), return RVA."""
    if insn.mnemonic in ("cmp", "test"):
        for _, rva in global_mem_operands(image, insn):
            if image.is_writable_rva(rva):
                return rva
    elif insn.mnemonic in ("mov", "movzx", "movsx", "movsxd"):
        if len(insn.operands) == 2 and insn.operands[0].type == CS_OP_REG:
            rva = mem_target_rva(image, insn, insn.operands[1])
            if rva is not None and image.is_writable_rva(rva):
                return rva
    return None


# ---------------------------------------------------------------------------
# Pass 1: thunks + candidate function starts
# ---------------------------------------------------------------------------
def build_thunk_map(image):
    """Find `jmp [import]` stubs so `call thunk` resolves to the API name."""
    for region in image.code_regions():
        for insn in image.md.disasm(region.data, image.rva_to_va(region.rva)):
            if insn.mnemonic != "jmp" or not insn.operands:
                continue
            rva = mem_target_rva(image, insn, insn.operands[0])
            if rva is not None and rva in image.imports:
                image.thunks[image.va_to_rva(insn.address)] = rva


def collect_function_starts(image):
    """Linear sweep for `call rel32` destinations, plus entry/exports."""
    starts = set(getattr(image, "entry_points", set()))
    for region in image.code_regions():
        for insn in image.md.disasm(region.data, image.rva_to_va(region.rva)):
            if insn.mnemonic != "call" or not insn.operands:
                continue
            op = insn.operands[0]
            if op.type != CS_OP_IMM:
                continue
            rva = image.va_to_rva(op.imm)
            if image.is_exec_rva(rva) and rva not in image.thunks:
                starts.add(rva)
    return sorted(starts)


# ---------------------------------------------------------------------------
# Pass 2: per-function recursive-descent disassembly
# ---------------------------------------------------------------------------
def disasm_function(image, start_rva):
    """Walk one function following intra-procedural flow. Returns insns sorted
    by address."""
    insns = OrderedDict()
    worklist = [start_rva]
    while worklist:
        rva = worklist.pop()
        while True:
            if rva in insns or not image.is_exec_rva(rva):
                break
            if len(insns) >= MAX_FUNC_INSNS:
                return [insns[k] for k in sorted(insns)]
            chunk = image.read_rva(rva, 16)
            if not chunk:
                break
            insn = next(image.md.disasm(chunk, image.rva_to_va(rva), 1), None)
            if insn is None:
                break
            insns[rva] = insn
            mnem = insn.mnemonic

            if mnem in TERMINATORS or mnem.startswith("int3"):
                break
            if mnem == "jmp":
                if insn.operands and insn.operands[0].type == CS_OP_IMM:
                    tgt = image.va_to_rva(insn.operands[0].imm)
                    if image.is_exec_rva(tgt):
                        worklist.append(tgt)
                break
            if mnem in COND_JUMPS:
                if insn.operands and insn.operands[0].type == CS_OP_IMM:
                    tgt = image.va_to_rva(insn.operands[0].imm)
                    if image.is_exec_rva(tgt):
                        worklist.append(tgt)
            rva += insn.size
    return [insns[k] for k in sorted(insns)]


# ---------------------------------------------------------------------------
# The matcher
# ---------------------------------------------------------------------------
class Match:
    def __init__(self, func_rva):
        self.func_rva = func_rva
        self.flag_rva = None
        self.flag_test = None       # (insn_addr, text)
        self.flag_set = None
        self.pointers = OrderedDict()   # {ptr_rva: {"api":.., "store":.., "calls":[]}}

    @property
    def score(self):
        n = len(self.pointers)
        called = sum(1 for p in self.pointers.values() if p["calls"])
        named = sum(1 for p in self.pointers.values() if p["api"])
        return n * 2 + called * 2 + named + (2 if self.flag_set else 0)


def analyse_function(image, func_rva, min_ptrs=2, require_call=True):
    insns = disasm_function(image, func_rva)
    if len(insns) < 6:
        return None

    # --- collect the GetProcAddress -> store-to-global pairs ---------------
    ptr_stores = OrderedDict()          # {ptr_rva: (call_insn, store_insn, api)}
    for i, insn in enumerate(insns):
        if insn.mnemonic not in ("call", "jmp"):
            continue
        tgt = call_target(image, insn)
        if not tgt or tgt[0] != "import" or tgt[1] not in RESOLVER_NAMES:
            continue
        api = guess_requested_api(image, insns, i)
        for j in range(i + 1, min(i + 1 + STORE_WINDOW, len(insns))):
            ptr_rva = stores_return_value(image, insns[j])
            if ptr_rva is not None:
                ptr_stores.setdefault(ptr_rva, (insn, insns[j], api))
                break

    if len(ptr_stores) < min_ptrs:
        return None

    # --- indirect calls through those globals -----------------------------
    ptr_calls = {rva: [] for rva in ptr_stores}
    for insn in insns:
        if insn.mnemonic not in ("call", "jmp"):
            continue
        tgt = call_target(image, insn)
        if tgt and tgt[0] == "indirect_global" and tgt[1] in ptr_calls:
            ptr_calls[tgt[1]].append(insn.address)
    if require_call and not any(ptr_calls.values()):
        return None

    # --- the flag: a global that is tested+branched AND set to non-zero ----
    tested = OrderedDict()
    for i, insn in enumerate(insns):
        rva = reads_global_for_test(image, insn)
        if rva is None or rva in ptr_stores:
            continue
        for j in range(i + 1, min(i + 1 + BRANCH_WINDOW, len(insns))):
            if insns[j].mnemonic in COND_JUMPS:
                tested.setdefault(rva, insn)
                break

    written = OrderedDict()
    for insn in insns:
        rva = stores_nonzero_imm(image, insn)
        if rva is not None and rva not in ptr_stores:
            written.setdefault(rva, insn)

    flag_rva = next((r for r in tested if r in written), None)
    if flag_rva is None:
        return None

    m = Match(func_rva)
    m.flag_rva = flag_rva
    m.flag_test = tested[flag_rva]
    m.flag_set = written[flag_rva]
    for rva, (call_insn, store_insn, api) in ptr_stores.items():
        m.pointers[rva] = {
            "api": api,
            "resolver_call": call_insn.address,
            "store": store_insn.address,
            "calls": ptr_calls[rva],
        }
    return m


def guess_requested_api(image, insns, call_index):
    """Best-effort: find the string pushed/lea'd as GetProcAddress' 2nd arg."""
    lo = max(0, call_index - 12)
    for insn in reversed(insns[lo:call_index]):
        cands = []
        if insn.mnemonic == "lea":
            for _, rva in global_mem_operands(image, insn):
                cands.append(rva)
        elif insn.mnemonic in ("push", "mov") and insn.operands:
            for op in insn.operands:
                if op.type == CS_OP_IMM and image.in_image(image.va_to_rva(op.imm)):
                    cands.append(image.va_to_rva(op.imm))
        for rva in cands:
            s = image.cstring_at(rva)
            if s and len(s) >= 4:
                return s
    return None


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def fmt_loc(image, rva):
    off = image.rva_to_offset(rva)
    region = image.region_of(rva)
    sec = region.name if region else "?"
    off_s = f"file 0x{off:X}" if off is not None else "file n/a (virtual)"
    return f"RVA 0x{rva:X}  (VA 0x{image.rva_to_va(rva):X}, {off_s}, {sec})"


def report(image, matches, verbose=False):
    if not matches:
        print("No lazy-import initialisation functions matched.")
        return
    print(f"\n{len(matches)} candidate function(s), best first:\n")
    for m in matches:
        print("=" * 74)
        print(f"function      {fmt_loc(image, m.func_rva)}   [score {m.score}]")
        print(f"init flag     {fmt_loc(image, m.flag_rva)}")
        print(f"  tested at   0x{m.flag_test.address:X}   "
              f"{m.flag_test.mnemonic} {m.flag_test.op_str}")
        print(f"  set at      0x{m.flag_set.address:X}   "
              f"{m.flag_set.mnemonic} {m.flag_set.op_str}")
        for n, (rva, info) in enumerate(m.pointers.items(), 1):
            api = info["api"] or "<unresolved name>"
            print(f"fn pointer {n}  {fmt_loc(image, rva)}")
            print(f"  api         {api}")
            print(f"  resolved at 0x{info['resolver_call']:X}"
                  f" -> stored 0x{info['store']:X}")
            calls = ", ".join(f"0x{a:X}" for a in info["calls"]) or "none seen"
            print(f"  called at   {calls}")
        if verbose:
            print("-" * 74)
            for insn in disasm_function(image, m.func_rva):
                print(f"  0x{insn.address:X}  {insn.mnemonic:<8} {insn.op_str}")
    print("=" * 74)


# ---------------------------------------------------------------------------
# Self-test: hand-assembled x64 image exercising the exact pattern
# ---------------------------------------------------------------------------
def build_synthetic_image():
    base = 0x140000000
    text_rva, rdata_rva, data_rva = 0x1000, 0x2000, 0x3000
    iat_gpa = 0x2100
    str1, str2 = 0x2200, 0x2210
    flag, ptr1, ptr2 = 0x3000, 0x3008, 0x3010

    code = bytearray()
    cur = text_rva

    def emit(raw):
        nonlocal cur
        code.extend(raw)
        cur += len(raw)

    def riprel(opc, target, trailing=b""):
        """opc + disp32 + trailing, with disp computed from end-of-insn."""
        nonlocal cur
        length = len(opc) + 4 + len(trailing)
        disp = target - (cur + length)
        emit(opc + struct.pack("<i", disp) + trailing)

    emit(b"\x48\x83\xEC\x28")                      # sub rsp, 0x28
    riprel(b"\x83\x3D", flag, b"\x00")             # cmp dword [flag], 0
    jne_at = cur
    emit(b"\x75\x00")                              # jne skip  (patched below)
    emit(b"\x31\xC9")                              # xor ecx, ecx
    riprel(b"\x48\x8D\x15", str1)                  # lea rdx, [str1]
    riprel(b"\xFF\x15", iat_gpa)                   # call [GetProcAddress]
    riprel(b"\x48\x89\x05", ptr1)                  # mov [ptr1], rax
    emit(b"\x31\xC9")                              # xor ecx, ecx
    riprel(b"\x48\x8D\x15", str2)                  # lea rdx, [str2]
    riprel(b"\xFF\x15", iat_gpa)                   # call [GetProcAddress]
    riprel(b"\x48\x89\x05", ptr2)                  # mov [ptr2], rax
    riprel(b"\xC7\x05", flag, struct.pack("<I", 1))  # mov dword [flag], 1
    skip_rva = cur
    riprel(b"\xFF\x15", ptr1)                      # call [ptr1]
    riprel(b"\xFF\x15", ptr2)                      # call [ptr2]
    emit(b"\x48\x83\xC4\x28")                      # add rsp, 0x28
    emit(b"\xC3")                                  # ret
    code[jne_at - text_rva + 1] = skip_rva - (jne_at + 2)

    # a decoy caller so the linear sweep discovers the function
    caller_rva = cur
    emit(b"\xE8" + struct.pack("<i", text_rva - (cur + 5)))   # call func
    emit(b"\xC3")

    rdata = bytearray(b"\x00" * 0x400)
    rdata[str1 - rdata_rva:str1 - rdata_rva + 11] = b"NtQueryFoo\x00"
    rdata[str2 - rdata_rva:str2 - rdata_rva + 9] = b"NtSetBar\x00"

    regions = [
        Region(".text", text_rva, 0x1000, bytes(code), True, False, 0x400),
        Region(".rdata", rdata_rva, 0x1000, bytes(rdata), False, False, 0x1400),
        Region(".data", data_rva, 0x1000, b"\x00" * 0x100, False, True, 0x2400),
    ]
    img = Image(base, 64, regions, {iat_gpa: ("kernel32.dll", "GetProcAddress")})
    img.entry_points = {caller_rva}
    expected = {"func": text_rva, "flag": flag, "ptrs": [ptr1, ptr2]}
    return img, expected


def build_synthetic_image_x86():
    """Same idiom, 32-bit: absolute addressing, stack args, mov/test flag."""
    base = 0x10000000
    text_rva, rdata_rva, data_rva = 0x1000, 0x2000, 0x3000
    iat_gpa = 0x2100
    str1, str2 = 0x2200, 0x2210
    flag, ptr1, ptr2 = 0x3000, 0x3004, 0x3008
    va = lambda rva: base + rva

    code = bytearray()
    cur = text_rva

    def emit(raw):
        nonlocal cur
        code.extend(raw)
        cur += len(raw)

    emit(b"\xA1" + struct.pack("<I", va(flag)))          # mov eax, [flag]
    emit(b"\x85\xC0")                                    # test eax, eax
    jnz_at = cur
    emit(b"\x75\x00")                                    # jnz skip (patched)
    emit(b"\x68" + struct.pack("<I", va(str1)))          # push offset "NtQueryFoo"
    emit(b"\x6A\x00")                                    # push 0
    emit(b"\xFF\x15" + struct.pack("<I", va(iat_gpa)))   # call [GetProcAddress]
    emit(b"\xA3" + struct.pack("<I", va(ptr1)))          # mov [ptr1], eax
    emit(b"\x68" + struct.pack("<I", va(str2)))          # push offset "NtSetBar"
    emit(b"\x6A\x00")                                    # push 0
    emit(b"\xFF\x15" + struct.pack("<I", va(iat_gpa)))   # call [GetProcAddress]
    emit(b"\xA3" + struct.pack("<I", va(ptr2)))          # mov [ptr2], eax
    emit(b"\xC7\x05" + struct.pack("<I", va(flag)) + struct.pack("<I", 1))
    skip_rva = cur
    emit(b"\xFF\x15" + struct.pack("<I", va(ptr1)))      # call [ptr1]
    emit(b"\xFF\x15" + struct.pack("<I", va(ptr2)))      # call [ptr2]
    emit(b"\xC3")                                        # ret
    code[jnz_at - text_rva + 1] = skip_rva - (jnz_at + 2)

    caller_rva = cur
    emit(b"\xE8" + struct.pack("<i", text_rva - (cur + 5)))
    emit(b"\xC3")

    rdata = bytearray(b"\x00" * 0x400)
    rdata[str1 - rdata_rva:str1 - rdata_rva + 11] = b"NtQueryFoo\x00"
    rdata[str2 - rdata_rva:str2 - rdata_rva + 9] = b"NtSetBar\x00"

    regions = [
        Region(".text", text_rva, 0x1000, bytes(code), True, False, 0x400),
        Region(".rdata", rdata_rva, 0x1000, bytes(rdata), False, False, 0x1400),
        Region(".data", data_rva, 0x1000, b"\x00" * 0x100, False, True, 0x2400),
    ]
    img = Image(base, 32, regions, {iat_gpa: ("kernel32.dll", "GetProcAddress")})
    img.entry_points = {caller_rva}
    return img, {"func": text_rva, "flag": flag, "ptrs": [ptr1, ptr2]}


def check_case(label, image, exp, verbose=False):
    build_thunk_map(image)
    starts = collect_function_starts(image)
    assert exp["func"] in starts, f"{label}: start not discovered: {starts}"

    matches = [m for m in (analyse_function(image, s) for s in starts) if m]
    assert len(matches) == 1, f"{label}: expected 1 match, got {len(matches)}"
    m = matches[0]
    assert m.func_rva == exp["func"], f"{label}: func {m.func_rva:#x}"
    assert m.flag_rva == exp["flag"], f"{label}: flag {m.flag_rva:#x}"
    assert sorted(m.pointers) == exp["ptrs"], \
        f"{label}: ptrs {[hex(x) for x in m.pointers]}"
    apis = [i["api"] for i in m.pointers.values()]
    assert apis == ["NtQueryFoo", "NtSetBar"], f"{label}: apis {apis}"
    for info in m.pointers.values():
        assert info["calls"], f"{label}: no indirect call through pointer"
    print(f"\n### {label}")
    report(image, matches, verbose=verbose)


def self_test():
    img64, exp64 = build_synthetic_image()
    check_case("x86-64 (rip-relative, cmp/jne)", img64, exp64, verbose=True)
    img32, exp32 = build_synthetic_image_x86()
    check_case("x86-32 (absolute, mov/test/jnz)", img32, exp32, verbose=True)
    print("\nself-test: OK (2/2 cases)")


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path", nargs="?", help="PE file to analyse")
    ap.add_argument("--min-ptrs", type=int, default=2,
                    help="minimum distinct resolved pointers (default 2)")
    ap.add_argument("--no-require-call", action="store_true",
                    help="do not require an indirect call through the pointers")
    ap.add_argument("--resolver", action="append", default=[],
                    help="extra resolver API name (repeatable)")
    ap.add_argument("--verbose", action="store_true", help="dump matched functions")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        self_test()
        return
    if not args.path:
        ap.error("a PE path is required (or use --self-test)")

    RESOLVER_NAMES.update(args.resolver)

    image = PEImage(args.path)
    print(f"{args.path}: {image.bits}-bit, base 0x{image.image_base:X}, "
          f"{len(image.regions)} sections, {len(image.imports)} imports")

    build_thunk_map(image)
    starts = collect_function_starts(image)
    print(f"thunks: {len(image.thunks)}   candidate functions: {len(starts)}")

    if not any(n in RESOLVER_NAMES for _, n in image.imports.values()):
        print("note: no resolver API in the import table -- the resolver may be "
              "loaded dynamically, so nothing will match.")

    matches = []
    for rva in starts:
        try:
            m = analyse_function(image, rva, args.min_ptrs,
                                 not args.no_require_call)
        except Exception as e:                      # keep going on odd code
            print(f"  warn: 0x{rva:X}: {e}", file=sys.stderr)
            continue
        if m:
            matches.append(m)

    matches.sort(key=lambda m: (-m.score, m.func_rva))
    report(image, matches, args.verbose)


if __name__ == "__main__":
    main()
