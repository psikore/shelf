# PogoJumper

Static analysis helpers for x64 PE modules, aimed at recovering things the file
headers don't hand you directly.

- **PogoJumper** (C#, `PogoJumper/`) — reads a module's POGO debug entry to
  recover the COMDAT-level section list (`.text$mn`, `.data$zz`, ...) and predict
  the loaded RVA of a group. See `PogoJumper.exe <dll> [section]`.
- **find_global_addr.py** (Python) — locates the global variable that holds a
  runtime-resolved function pointer.
- **find_amsi_globals.py** (Python) — targeted: finds clr.dll's AMSI init
  function and the four globals it owns (the two fn pointers, the
  `HAMSICONTEXT*`, and the init flag).
- **find_pe_timestamp.py** (Python) — prints the linker PE timestamp
  (`IMAGE_FILE_HEADER.TimeDateStamp`) from an image on disk.
- **find_pe_imagesize.py** (Python) — prints `IMAGE_OPTIONAL_HEADER.SizeOfImage`.
- **find_pe_pdbinfo.py** (Python) — prints the CodeView PDB GUID / Age / name.
- **TimestampProbe** (C#, `TimestampProbe/`) — reads the same timestamp
  *dynamically* from a module mapped in the running process.
- **crosscheck_timestamp.ps1** (PowerShell) — runs both of the above and
  confirms the in-memory and on-disk timestamps agree.
- **Get-MsSymbols.ps1** (PowerShell) — builds the Microsoft symbol-server URLs
  for a DLL and downloads its symbols (PDB) and a copy of the binary.

## find_global_addr.py

Modules often resolve a function with `GetProcAddress` at runtime and store the
result in a global. Nothing in the PE headers records where that global lives —
a disassembler finds it from the code. This script reproduces that reasoning:

1. Find the `"<Name>"` ASCII string (the `GetProcAddress` argument).
2. Byte-scan `.text` for the `lea reg,[rip -> string]` that loads it.
3. Disassemble forward to the `call [GetProcAddress]` and the following
   `mov [rip -> global], rax`. The store's destination is the global's RVA.

It confirms the intervening `call` actually targets the `GetProcAddress` IAT slot,
so it won't latch onto an unrelated store.

### Requirements

- Python 3.8+
- `pip install capstone pefile`
- x64 (PE32+) target images only

### Usage

```sh
# Look up specific symbols instead
python find_global_addr.py path\to\module.dll symbol1 symbol2

# Also predict runtime VAs against a live module base (from your debugger /
# process tooling). ASLR relocates the module, so pass the actual load address.
python find_global_addr.py path\to\clr.dll --base 0x7ffab1230000 symbol_name
```

Any `GetProcAddress`-resolved symbol works — pass the exported name(s) as arguments.

Columns: the symbol name, the global's RVA, its VA at the module's preferred
base, the live VA (with `--base`), the on-disk file offset, the containing
section, and the `lea` site that referenced the string. 

The runtime address of anything is `<live base> + RVA`. `--base` applies that to
each global and to the `.data` section start; without it, only the preferred-base
VAs are shown (correct only when ASLR doesn't relocate the module).

### Notes / limitations

- x64 only. The `lea`/`mov` encoding scan is 64-bit specific.
- Symbol names must match the `GetProcAddress` string exactly (case-sensitive).
- Symbols the module doesn't resolve print `string not found` and are skipped.
- If a store is found without a preceding `GetProcAddress` call, the line is
  flagged so you can eyeball it — the pattern matched loosely.

## find_amsi_globals.py

Targeted counterpart to `find_global_addr.py`: instead of one pointer at a time,
it finds the single CLR function that sets up AMSI and reports the **four** globals
that function owns, all in one shot:

1. the `AmsiInitialize` function-pointer global,
2. the `AmsiScanBuffer` function-pointer global,
3. the `HAMSICONTEXT*` context pointer the function publishes, and
4. the one-shot "AMSI initialised" flag.

Everything is derived from the code pattern (nothing is hardcoded): it locates the
two `GetProcAddress` resolutions, aligns and bounds the enclosing function, then
picks out the context global (a writable pointer that is both read and written,
excluding the two fn pointers) and the flag (a writable global that is both
tested-with-a-branch and set to a non-zero immediate).

### Requirements

- Python 3.8+, `pip install pefile capstone`
- x64 (PE32+) target

### Usage

```sh
# Static (preferred-base VAs)
python find_amsi_globals.py "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll"

# Also print live VAs against a running module base (from a debugger / probe)
python find_amsi_globals.py path\to\clr.dll --base 0x7ffab1230000
```

### Example output

```
image: C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
base 0x180000000, GetProcAddress IAT ['0x741778']

function entry   RVA 0x0058C024  (VA 0x18058C024, file 0x58B424, .text)
  spans 0x58C024..0x58C1C5, 104 instructions

AmsiInitialize ptr  RVA 0x00929880  (VA 0x180929880, file 0x927680, .data)
    resolved 0x58C0B1 -> stored 0x58C0B7
AmsiScanBuffer ptr  RVA 0x00929890  (VA 0x180929890, file 0x927690, .data)
    resolved 0x58C0E7 -> stored 0x58C0ED
HAMSICONTEXT* ptr   RVA 0x00929888  (VA 0x180929888, file 0x927688, .data)
    published 0x58C103
init flag           RVA 0x0092A748  (VA 0x18092A748, file 0x928548, .data)
    tested 0x58C072, set 0x58C113
```

The three pointers sit in a contiguous 24-byte block — effectively
`struct { PFN AmsiInitialize; HAMSICONTEXT ctx; PFN AmsiScanBuffer; }` — with the
byte flag separately at `0x92A748`. `--base` adds a `live VA` to each line; the
process exits 0 only when all four globals are found.

## find_pe_timestamp.py

Prints the linker timestamp (`IMAGE_FILE_HEADER.TimeDateStamp`) plus the
`FileVersion` / `ProductVersion` strings from the VERSIONINFO resource, for one or
more images. Timestamp parsing is dependency-free (`struct`); the version strings
use `pefile` (`pip install pefile`) and degrade to `<pefile not installed>` /
`<no version resource>` if unavailable.

```sh
python find_pe_timestamp.py path\to\module.dll [more.dll ...]
```

```
C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
  TimeDateStamp: 0x69F01F59  ->  2026-04-28 02:45:45 UTC
  FileVersion: 4.8.9337.0 built by: NET481REL1LAST_25H2_C
  ProductVersion: 4.8.9337.0
C:\Windows\System32\kernel32.dll
  TimeDateStamp: 0xE1D1980A  ->  2090-01-20 15:32:26 UTC  (implausible - likely a deterministic-build hash, not a real time)
  FileVersion: 10.0.26100.8972 (WinBuild.160101.0800)
  ProductVersion: 10.0.26100.8972
```

The version strings are read from StringFileInfo — the same values Win32
`GetFileVersionInfo` / .NET `FileVersionInfo` return — so they line up with the
dynamic `TimestampProbe` output for cross-checking.

Modern reproducible ("deterministic") builds store a content hash in the
timestamp field instead of a real time; the script flags values that fall outside
a sane linker window so you don't misread a hash as a build date.

## find_pe_imagesize.py

Prints `IMAGE_OPTIONAL_HEADER.SizeOfImage` (the in-memory image size, rounded to
`SectionAlignment`). Dependency-free `struct` parsing. This field lives at the
same optional-header offset for PE32 and PE32+.

```sh
python find_pe_imagesize.py path\to\module.dll [more.dll ...]
```

```
C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
  SizeOfImage: 0x009A4000  (10108928 bytes, PE32+)
```

Together with `TimeDateStamp` this forms the Microsoft symbol-server key for the
**binary** (see `Get-MsSymbols.ps1`).

## find_pe_pdbinfo.py

Prints the CodeView PDB identity — GUID, Age, and PDB file name — parsed from the
debug directory (dependency-free; handles modern `RSDS` and legacy `NB10`).

```sh
python find_pe_pdbinfo.py path\to\module.dll [more.dll ...]
```

```
C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
  PdbFileName: clr.pdb
  GUID: 5B12C533CBC747DE987540B8AAC48F25   Age: 3   (RSDS)
  SymbolKey: 5B12C533CBC747DE987540B8AAC48F253
```

`SymbolKey` (`<GUID><Age>`) is the Microsoft symbol-server key for the **PDB**.
Note this is keyed by GUID+Age, *not* TimeDateStamp/SizeOfImage — those key the
binary, a common point of confusion.

## Get-MsSymbols.ps1

Combines the three field extractors to build the two Microsoft symbol-server URLs
for a DLL and download them into `-OutDir`:

- **binary** (a copy of the DLL): `<name>/<TimeDateStamp:08X><SizeOfImage:X>/<name>`
  — from `find_pe_timestamp.py` + `find_pe_imagesize.py`.
- **symbols** (the PDB): `<pdbname>/<GUID><Age>/<pdbname>` — from
  `find_pe_pdbinfo.py`.

```powershell
# Print the URLs only (no network) — -Offline and -UrlOnly are equivalent
.\Get-MsSymbols.ps1 -Path C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll -Offline

# Download PDB + binary into .\symbols
.\Get-MsSymbols.ps1 -Path .\some.dll -OutDir .\symbols

# No file on hand? Supply the fields directly (e.g. from a crash dump or `!lmi`).
# -Name/-TimeDateStamp/-SizeOfImage build the binary URL (hex, 0x optional):
.\Get-MsSymbols.ps1 -Manual -Name clr.dll -TimeDateStamp 0x69F01F59 -SizeOfImage 0x9A4000 -Offline

# Add -PdbName/-SymbolKey (from find_pe_pdbinfo.py) to also build the symbols URL:
.\Get-MsSymbols.ps1 -Manual -Name clr.dll -TimeDateStamp 69F01F59 -SizeOfImage 9A4000 `
    -PdbName clr.pdb -SymbolKey 5B12C533CBC747DE987540B8AAC48F253
```

```
module : clr.dll
binary : https://msdl.microsoft.com/download/symbols/clr.dll/69F01F599A4000/clr.dll
symbols: https://msdl.microsoft.com/download/symbols/clr.pdb/5B12C533CBC747DE987540B8AAC48F253/clr.pdb
```

Two input modes: **`-Path`** derives every field from the on-disk image (via the
`find_pe_*.py` helpers), while **`-Manual`** takes the fields directly so no file
is needed — useful for reconstructing a URL for a DLL you don't have locally.
Manual binary URL needs `-Name -TimeDateStamp -SizeOfImage` (hex, `0x` optional);
the symbols URL additionally needs `-PdbName -SymbolKey`.

Other parameters: `-OutDir` (default `.\symbols`), `-ServerBase` (default
`https://msdl.microsoft.com/download/symbols`), `-Python` (default `python`),
`-UrlOnly` / `-Offline` (print URLs, skip download — no network). If the direct path
404s it retries the legacy compressed path (final char `_`, a `.cab`) and expands
it with `expand.exe`. Requests use the `Microsoft-Symbol-Server/10.0.0.0`
user-agent.

## TimestampProbe

Reads the same `TimeDateStamp` field, but from the module **mapped in the running
process** rather than the file on disk — walking `MZ -> e_lfanew -> "PE\0\0" ->
IMAGE_FILE_HEADER` in its own address space via `Marshal.Read*`. It's the dynamic
counterpart to `find_pe_timestamp.py`.

### Build

```sh
# Roslyn (VS 2022 MSBuild).
"C:\Program Files\Microsoft Visual Studio\2022\Professional\MSBuild\Current\Bin\MSBuild.exe" TimestampProbe\TimestampProbe.csproj
```

### Usage

```sh
# Default: clr.dll (always loaded in a .NET Framework host)
TimestampProbe.exe

# Any already-loaded module by name, or a path to a DLL (it is LoadLibrary'd
# first if not already mapped).
TimestampProbe.exe kernel32.dll
TimestampProbe.exe C:\path\to\some.dll
```

```
pid: 34972 (x64)
module: C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
base: 0x7FF85AA60000
TimeDateStamp: 0x69F01F59  ->  2026-04-28 02:45:45 UTC
FileVersion: 4.8.9337.0 built by: NET481REL1LAST_25H2_C
ProductVersion: 4.8.9337.0
```

`FileVersion` / `ProductVersion` come from the file's VERSIONINFO resource, read
off the path the loader actually mapped (`module:` above), so they always describe
the real backing file rather than an assumed name.

Must run x64 so it hosts the 64-bit modules (pinned to `x64` / `v4.8`).

## crosscheck_timestamp.ps1

Runs `TimestampProbe.exe` (dynamic, in-memory) and `find_pe_timestamp.py`
(static, on-disk) against the same module and compares `TimeDateStamp`,
`FileVersion`, and `ProductVersion`, reporting each field plus an overall
`MATCH` / `MISMATCH`. It takes the file path to compare from the probe's own
output, so both sides look at exactly the module that is actually loaded.

```powershell
.\crosscheck_timestamp.ps1                       # clr.dll
.\crosscheck_timestamp.ps1 -Module kernel32.dll
.\crosscheck_timestamp.ps1 -Module C:\path\to\some.dll
```

Parameters: `-Module` (name or path, default `clr.dll`), `-Probe` (path to
`TimestampProbe.exe`), `-Python` (interpreter, default `python`). Exit code is 0
when every field matches, 1 otherwise.

```
== dynamic (in-memory) ==
  pid: 24260 (x64)
  module: C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
  base: 0x7FF85AA60000
  TimeDateStamp: 0x69F01F59  ->  2026-04-28 02:45:45 UTC
  FileVersion: 4.8.9337.0 built by: NET481REL1LAST_25H2_C
  ProductVersion: 4.8.9337.0

== static (on-disk) ==
  file: C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll
  ...
    TimeDateStamp: 0x69F01F59  ->  2026-04-28 02:45:45 UTC
    FileVersion: 4.8.9337.0 built by: NET481REL1LAST_25H2_C
    ProductVersion: 4.8.9337.0

field            dynamic / static
  TimeDateStamp  MATCH
      dynamic: 0x69F01F59
      static : 0x69F01F59
  FileVersion    MATCH
      dynamic: 4.8.9337.0 built by: NET481REL1LAST_25H2_C
      static : 4.8.9337.0 built by: NET481REL1LAST_25H2_C
  ProductVersion MATCH
      dynamic: 4.8.9337.0
      static : 4.8.9337.0

OVERALL: MATCH
```

A mismatch would mean the on-disk file isn't the image that's actually mapped —
e.g. the module was updated on disk after the process started, or something
rewrote the in-memory header.

### Notes

- Must run as an x64 .NET Framework process so it hosts `Framework64\...\clr.dll`
  (the build is pinned to `x64` / `v4.8`).
- The `--rva` values are specific to one clr.dll build; re-run `find_global_addr.py`
  if you point it at a different binary.

### REX Details

#### What a REX prefix is
x86-64 added a family of optional single-byte REX prefixes in the range 0x40–0x4F. When present, a REX prefix sits immediately before the opcode and extends the instruction in two ways: it can widen operands to 64 bits, and it supplies the extra high bits needed to address the 8 new registers (r8–r15) that 64-bit mode introduced.

The byte is structured as a fixed high nibble 0100 plus four one-bit flags:

 7 6 5 4 3 2 1 0
 0 1 0 0 W R X B
W — operand size. W=1 promotes the operation to 64-bit (e.g. rax instead of eax).
R — extends the ModR/M reg field (the register operand) to reach r8–r15.
X — extends the SIB index field (for scaled-index memory addressing).
B — extends the ModR/M rm / SIB base / opcode register field.
So the low nibble is just the WRXB bits. 0x40 is REX with all flags clear; 0x4F is all set.

#### Why exactly those four values
The scan is looking for lea r64, [rip+disp32] — a 64-bit lea loading a RIP-relative address into a general register. Two facts pin down which REX bytes can begin that instruction:

W must be 1. The target register is a 64-bit pointer (rax, rcx, … or r8–r15), so the instruction is operand-size 64. That forces the W bit set → low nibble 1xxx → byte 0x48 or higher within the REX range.

X is irrelevant / effectively 0 here. For a pure [rip+disp32] operand, the ModR/M is mod=00, rm=101 and there is no SIB byte — RIP-relative addressing doesn't use an index. So the X bit isn't exercised; the encoder emits it as 0.

That leaves W=1, X=0, and R/B free to be either value (depending on which destination register is used). Enumerating W=1, X=0 with R and B each 0 or 1:

Byte	W R X B	meaning	reachable dest register
0x48	1 0 0 0	REX.W	rax–rdi
0x49	1 0 0 1	REX.W + B	(B extends rm/base — see note)
0x4C	1 1 0 0	REX.W + R	r8–r15 as the dest (reg)
0x4D	1 1 0 1	REX.W + R + B	both extended
Those are precisely the four in the tuple. The gaps — 0x4A, 0x4B, 0x4E, 0x4F — are the ones with X=1, which can't appear on a RIP-relative lea because there's no index byte to extend.

#### One subtlety worth flagging
The comment abbreviates the flags as "W, WB, WR, WRB." For a lea, the destination register lives in the ModR/M reg field, which is extended by R, not B. So the register that actually changes the low nibble from 0x48→0x4C is the one selected by R. The B bit (0x49, 0x4D) extends the rm/base field — but in a [rip+disp32] operand the rm field is the fixed 101 that means "RIP," so B has nothing meaningful to extend there.

In practice, real compilers emit 0x48 or 0x4C for lea reg,[rip+…] (destination in rax–rdi vs r8–r15). Including 0x49 and 0x4D makes the scanner tolerant — it won't miss an odd encoding — at the negligible cost of a couple of theoretically-unusual prefixes. That over-inclusiveness is harmless because the match is confirmed afterward by the disp32 arithmetic pointing exactly at the target string, so a false REX byte can't produce a spurious hit.

Net: the tuple is "every REX byte that can legally start a 64-bit RIP-relative lea," which is W=1, X=0, R and B free → 0x48, 0x49, 0x4C, 0x4D.