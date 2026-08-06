# PogoJumper

Static analysis helpers for x64 PE modules, aimed at recovering things the file
headers don't hand you directly.

- **PogoJumper** (C#, `PogoJumper/`) — reads a module's POGO debug entry to
  recover the COMDAT-level section list (`.text$mn`, `.data$zz`, ...) and predict
  the loaded RVA of a group. See `PogoJumper.exe <dll> [section]`.
- **find_global_addr.py** (Python) — locates the global variable that holds a
  runtime-resolved function pointer.
- **find_pe_timestamp.py** (Python) — prints the linker PE timestamp
  (`IMAGE_FILE_HEADER.TimeDateStamp`) from an image on disk.
- **TimestampProbe** (C#, `TimestampProbe/`) — reads the same timestamp
  *dynamically* from a module mapped in the running process.
- **crosscheck_timestamp.ps1** (PowerShell) — runs both of the above and
  confirms the in-memory and on-disk timestamps agree.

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
