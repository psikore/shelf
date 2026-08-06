#!/usr/bin/env python3
"""Extract build-identity fields from a PE on disk: the linker timestamp
(IMAGE_FILE_HEADER.TimeDateStamp) plus the FileVersion / ProductVersion strings
from the VERSIONINFO resource.

TimeDateStamp is a 32-bit field in the COFF file header, set by the linker to the
UTC time the image was produced. Reproducible ("deterministic") builds instead
store a hash there, which shows up as an implausible date - the script flags that.

FileVersion / ProductVersion are read from the resource's StringFileInfo, the same
strings Win32 GetFileVersionInfo / .NET FileVersionInfo return, so they line up
with the dynamic TimestampProbe output.

    python find_pe_timestamp.py <pe-path> [<pe-path> ...]

Timestamp parsing is dependency-free; version strings need `pip install pefile`.
"""
import sys
import struct
from datetime import datetime, timezone


def pe_timestamp(path):
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError("not a MZ/PE image")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off:pe_off + 4] != b"PE\0\0":
        raise ValueError("bad PE signature")

    # IMAGE_FILE_HEADER starts after the 4-byte "PE\0\0" signature;
    # TimeDateStamp is at offset +4 within it.
    return struct.unpack_from("<I", data, pe_off + 4 + 4)[0]


def describe(stamp):
    if stamp == 0:
        return "0 (not set)"
    dt = datetime.fromtimestamp(stamp, tz=timezone.utc)
    # Anything outside a sane linker window is almost certainly a repro-build hash.
    plausible = 1990 <= dt.year <= datetime.now(timezone.utc).year + 1
    note = "" if plausible else "  (implausible - likely a deterministic-build hash, not a real time)"
    return f"{dt:%Y-%m-%d %H:%M:%S} UTC{note}"


def version_strings(path):
    """FileVersion / ProductVersion from the VERSIONINFO StringFileInfo.

    Returns (dict, error). error is a string when the values can't be read
    (pefile missing, or no version resource); the timestamp still prints.
    """
    try:
        import pefile
    except ImportError:
        return {}, "pefile not installed"

    pe = pefile.PE(path, fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])

        result = {}
        for group in getattr(pe, "FileInfo", []):
            # pefile nests FileInfo as a list of lists; tolerate either shape.
            entries = group if isinstance(group, list) else [group]
            for entry in entries:
                if getattr(entry, "Key", None) != b"StringFileInfo":
                    continue
                for table in entry.StringTable:
                    for k, v in table.entries.items():
                        result[k.decode(errors="replace")] = v.decode(errors="replace")
        if not result:
            return {}, "no version resource"
        return result, None
    finally:
        pe.close()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    rc = 0
    for path in sys.argv[1:]:
        try:
            stamp = pe_timestamp(path)
            print(f"{path}\n  TimeDateStamp: 0x{stamp:08X}  ->  {describe(stamp)}")
            vers, verr = version_strings(path)
            print(f"  FileVersion: {vers.get('FileVersion', '<none>') if not verr else '<' + verr + '>'}")
            print(f"  ProductVersion: {vers.get('ProductVersion', '<none>') if not verr else '<' + verr + '>'}")
        except Exception as ex:
            print(f"{path}\n  error: {ex}")
            rc = 2
    sys.exit(rc)


if __name__ == "__main__":
    main()
