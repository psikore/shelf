#!/usr/bin/env python3
"""Extract IMAGE_OPTIONAL_HEADER.SizeOfImage from a PE on disk.

SizeOfImage is the total size (bytes) of the image when loaded into memory,
rounded up to SectionAlignment. Together with IMAGE_FILE_HEADER.TimeDateStamp it
forms the key the Microsoft symbol server uses to serve the *binary* itself:

    <name>/<TimeDateStamp:08X><SizeOfImage:X>/<name>

(see find_pe_timestamp.py for the timestamp, and Get-MsSymbols.ps1 which combines
them). This field sits at the same optional-header offset (+56) for both PE32 and
PE32+, so no bitness-specific handling is needed. Dependency-free.

    python find_pe_imagesize.py <pe-path> [<pe-path> ...]
"""
import sys
import struct


def pe_size_of_image(path):
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError("not a MZ/PE image")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off:pe_off + 4] != b"PE\0\0":
        raise ValueError("bad PE signature")

    # Optional header starts after the 4-byte signature + 20-byte IMAGE_FILE_HEADER.
    opt = pe_off + 4 + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic not in (0x10B, 0x20B):
        raise ValueError(f"unexpected optional header magic 0x{magic:X}")

    # SizeOfImage is at optional-header offset 56 in BOTH PE32 and PE32+.
    size_of_image = struct.unpack_from("<I", data, opt + 56)[0]
    is64 = magic == 0x20B
    return size_of_image, is64


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    rc = 0
    for path in sys.argv[1:]:
        try:
            size, is64 = pe_size_of_image(path)
            fmt = "PE32+" if is64 else "PE32"
            print(f"{path}\n  SizeOfImage: 0x{size:08X}  ({size} bytes, {fmt})")
        except Exception as ex:
            print(f"{path}\n  error: {ex}")
            rc = 2
    sys.exit(rc)


if __name__ == "__main__":
    main()
