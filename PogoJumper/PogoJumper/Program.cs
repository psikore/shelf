using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

class Program
{
    const int IMAGE_DIRECTORY_ENTRY_DEBUG = 6;
    const int IMAGE_DEBUG_TYPE_POGO = 13;

    const int IMAGE_DEBUG_DIRECTORY_SIZE = 28;
    const ushort PE32_MAGIC = 0x10B;
    const ushort PE32PLUS_MAGIC = 0x20B;

    // Offsets inside IMAGE_OPTIONAL_HEADER
    const int OPT_IMAGEBASE_PE32 = 28;
    const int OPT_IMAGEBASE_PE32PLUS = 24;
    const int OPT_SECTIONALIGNMENT = 32;
    const int OPT_NUMBEROFRVAANDSIZES_PE32 = 92;
    const int OPT_NUMBEROFRVAANDSIZES_PE32PLUS = 108;
    const int OPT_DATADIRECTORY_PE32 = 96;
    const int OPT_DATADIRECTORY_PE32PLUS = 112;

    sealed class Section
    {
        public string Name;
        public uint VirtualSize;
        public uint VirtualAddress;
        public uint SizeOfRawData;
        public uint PointerToRawData;
    }

    sealed class DebugEntry
    {
        public uint Type;
        public uint SizeOfData;
        public uint AddressOfRawData;   // RVA of the blob once mapped
        public uint PointerToRawData;   // file offset of the blob
    }

    sealed class PogoEntry
    {
        public uint Rva;
        public uint Size;
        public string Name;
    }

    sealed class PeImage
    {
        public byte[] Data;
        public ushort Magic;
        public ulong ImageBase;
        public uint SectionAlignment;
        public List<Section> Sections = new List<Section>();
        public uint DebugDirRva;
        public uint DebugDirSize;

        public bool Is64 { get { return Magic == PE32PLUS_MAGIC; } }

        public long RvaToFileOffset(uint rva)
        {
            foreach (var s in Sections)
            {
                // Raw data is only ever SizeOfRawData bytes; anything past that is
                // zero-filled by the loader and has no file backing.
                uint span = Math.Min(s.VirtualSize == 0 ? s.SizeOfRawData : s.VirtualSize, s.SizeOfRawData);
                if (rva >= s.VirtualAddress && rva < s.VirtualAddress + span)
                    return s.PointerToRawData + (rva - s.VirtualAddress);
            }
            return -1;
        }

        public string SectionNameForRva(uint rva)
        {
            foreach (var s in Sections)
            {
                uint span = Math.Max(s.VirtualSize, s.SizeOfRawData);
                if (rva >= s.VirtualAddress && rva < s.VirtualAddress + span)
                    return s.Name;
            }
            return "<none>";
        }
    }

    static ushort U16(byte[] b, long o) { return (ushort)(b[o] | (b[o + 1] << 8)); }
    static uint U32(byte[] b, long o) { return (uint)(b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)); }
    static ulong U64(byte[] b, long o) { return U32(b, o) | ((ulong)U32(b, o + 4) << 32); }

    static PeImage LoadPe(string path)
    {
        byte[] data = File.ReadAllBytes(path);
        var pe = new PeImage { Data = data };

        if (data.Length < 0x40 || U16(data, 0) != 0x5A4D)
            throw new BadImageFormatException("Not a MZ image.");

        uint peOffset = U32(data, 0x3C);
        if (peOffset + 24 > data.Length || U32(data, peOffset) != 0x00004550)
            throw new BadImageFormatException("Bad PE signature.");

        // IMAGE_FILE_HEADER starts right after the 4-byte "PE\0\0" signature:
        //   Machine(2) NumberOfSections(2) TimeDateStamp(4) PointerToSymbolTable(4)
        //   NumberOfSymbols(4) SizeOfOptionalHeader(2) Characteristics(2)
        long fileHeader = peOffset + 4;
        ushort numberOfSections = U16(data, fileHeader + 2);
        ushort sizeOfOptionalHeader = U16(data, fileHeader + 16);

        long optHeader = fileHeader + 20;
        pe.Magic = U16(data, optHeader);
        if (pe.Magic != PE32_MAGIC && pe.Magic != PE32PLUS_MAGIC)
            throw new BadImageFormatException("Unexpected optional header magic 0x" + pe.Magic.ToString("X"));

        pe.ImageBase = pe.Is64
            ? U64(data, optHeader + OPT_IMAGEBASE_PE32PLUS)
            : U32(data, optHeader + OPT_IMAGEBASE_PE32);
        pe.SectionAlignment = U32(data, optHeader + OPT_SECTIONALIGNMENT);

        uint numberOfRvaAndSizes = U32(data, optHeader +
            (pe.Is64 ? OPT_NUMBEROFRVAANDSIZES_PE32PLUS : OPT_NUMBEROFRVAANDSIZES_PE32));
        long dataDirectory = optHeader + (pe.Is64 ? OPT_DATADIRECTORY_PE32PLUS : OPT_DATADIRECTORY_PE32);

        if (numberOfRvaAndSizes > IMAGE_DIRECTORY_ENTRY_DEBUG)
        {
            long dbg = dataDirectory + IMAGE_DIRECTORY_ENTRY_DEBUG * 8;
            pe.DebugDirRva = U32(data, dbg);
            pe.DebugDirSize = U32(data, dbg + 4);
        }

        // Section table follows the optional header, whose real size is in the file header.
        long sectionTable = optHeader + sizeOfOptionalHeader;
        for (int i = 0; i < numberOfSections; i++)
        {
            long o = sectionTable + i * 40;
            if (o + 40 > data.Length)
                throw new BadImageFormatException("Truncated section table.");

            pe.Sections.Add(new Section
            {
                Name = Encoding.ASCII.GetString(data, (int)o, 8).TrimEnd('\0'),
                VirtualSize = U32(data, o + 8),
                VirtualAddress = U32(data, o + 12),
                SizeOfRawData = U32(data, o + 16),
                PointerToRawData = U32(data, o + 20),
            });
        }

        return pe;
    }

    static List<DebugEntry> ReadDebugDirectory(PeImage pe)
    {
        var result = new List<DebugEntry>();
        if (pe.DebugDirRva == 0 || pe.DebugDirSize == 0)
            return result;

        long offset = pe.RvaToFileOffset(pe.DebugDirRva);
        if (offset < 0)
            throw new BadImageFormatException("Debug directory RVA 0x" + pe.DebugDirRva.ToString("X8") + " is not in any section.");

        int count = (int)(pe.DebugDirSize / IMAGE_DEBUG_DIRECTORY_SIZE);
        for (int i = 0; i < count; i++)
        {
            long o = offset + i * IMAGE_DEBUG_DIRECTORY_SIZE;
            if (o + IMAGE_DEBUG_DIRECTORY_SIZE > pe.Data.Length)
                break;

            // Characteristics(4) TimeDateStamp(4) MajorVersion(2) MinorVersion(2)
            // Type(4) SizeOfData(4) AddressOfRawData(4) PointerToRawData(4)
            result.Add(new DebugEntry
            {
                Type = U32(pe.Data, o + 12),
                SizeOfData = U32(pe.Data, o + 16),
                AddressOfRawData = U32(pe.Data, o + 20),
                PointerToRawData = U32(pe.Data, o + 24),
            });
        }
        return result;
    }

    static string DebugTypeName(uint type)
    {
        switch (type)
        {
            case 0: return "UNKNOWN";
            case 1: return "COFF";
            case 2: return "CODEVIEW";
            case 3: return "FPO";
            case 4: return "MISC";
            case 5: return "EXCEPTION";
            case 6: return "FIXUP";
            case 7: return "OMAP_TO_SRC";
            case 8: return "OMAP_FROM_SRC";
            case 9: return "BORLAND";
            case 10: return "RESERVED10";
            case 11: return "CLSID";
            case 12: return "VC_FEATURE";
            case 13: return "POGO";
            case 14: return "ILTCG";
            case 15: return "MPX";
            case 16: return "REPRO";
            case 20: return "EX_DLLCHARACTERISTICS";
            default: return "TYPE_" + type;
        }
    }

    static string PogoSignatureName(uint sig)
    {
        var chars = new char[4];
        for (int i = 0; i < 4; i++)
        {
            byte c = (byte)(sig >> (i * 8));
            chars[i] = (c >= 0x20 && c <= 0x7E) ? (char)c : '.';
        }
        return "0x" + sig.ToString("X8") + " '" + new string(chars) + "'";
    }

    // The POGO blob is: DWORD signature, then a packed array of
    //   { DWORD rva; DWORD size; char name[]; }  each padded to a 4-byte boundary.
    static List<PogoEntry> ParsePogo(PeImage pe, byte[] blob, int start, out string error)
    {
        error = null;
        var entries = new List<PogoEntry>();
        int pos = start;

        while (pos + 8 < blob.Length)
        {
            uint rva = U32(blob, pos);
            uint size = U32(blob, pos + 4);

            int nameStart = pos + 8;
            int nameEnd = nameStart;
            while (nameEnd < blob.Length && blob[nameEnd] != 0)
            {
                byte c = blob[nameEnd];
                if (c < 0x20 || c > 0x7E)
                {
                    error = "non-printable byte in section name at blob offset 0x" + nameEnd.ToString("X");
                    return entries;
                }
                nameEnd++;
            }
            if (nameEnd >= blob.Length)
            {
                error = "unterminated section name at blob offset 0x" + nameStart.ToString("X");
                return entries;
            }
            if (nameEnd == nameStart)
            {
                // Empty name: trailing padding, we're done.
                break;
            }

            string name = Encoding.ASCII.GetString(blob, nameStart, nameEnd - nameStart);
            if (rva != 0 && pe.SectionNameForRva(rva) == "<none>")
            {
                error = "entry '" + name + "' has RVA 0x" + rva.ToString("X8") + " outside every section";
                return entries;
            }

            entries.Add(new PogoEntry { Rva = rva, Size = size, Name = name });

            int entryLen = 8 + (nameEnd - nameStart) + 1;
            entryLen = (entryLen + 3) & ~3;   // pad each record to 4 bytes
            pos += entryLen;
        }

        return entries;
    }

    static int Main(string[] args)
    {
        if (args.Length < 1 || args.Length > 2)
        {
            Console.WriteLine("Usage: PogoJumper.exe <dll path> [pogo section name]");
            Console.WriteLine("       default section name is .data$zz");
            return 1;
        }

        string path = args[0];
        string target = args.Length > 1 ? args[1] : ".data$zz";

        PeImage pe;
        try
        {
            pe = LoadPe(path);
        }
        catch (Exception ex)
        {
            Console.WriteLine("Failed to parse '" + path + "': " + ex.Message);
            return 2;
        }

        Console.WriteLine("Image        : " + Path.GetFullPath(path));
        Console.WriteLine("Format       : " + (pe.Is64 ? "PE32+" : "PE32") +
                          ", ImageBase 0x" + pe.ImageBase.ToString("X") +
                          ", SectionAlignment 0x" + pe.SectionAlignment.ToString("X"));
        Console.WriteLine("Debug dir    : RVA 0x" + pe.DebugDirRva.ToString("X8") +
                          ", size " + pe.DebugDirSize +
                          " (" + (pe.DebugDirSize / IMAGE_DEBUG_DIRECTORY_SIZE) + " entries)");

        List<DebugEntry> debugEntries;
        try
        {
            debugEntries = ReadDebugDirectory(pe);
        }
        catch (Exception ex)
        {
            Console.WriteLine(ex.Message);
            return 2;
        }

        for (int i = 0; i < debugEntries.Count; i++)
        {
            var d = debugEntries[i];
            Console.WriteLine("  [" + i + "] " + DebugTypeName(d.Type).PadRight(12) +
                              " size " + d.SizeOfData.ToString().PadLeft(6) +
                              "  rva 0x" + d.AddressOfRawData.ToString("X8") +
                              "  file 0x" + d.PointerToRawData.ToString("X8"));
        }

        DebugEntry pogo = null;
        foreach (var d in debugEntries)
        {
            if (d.Type == IMAGE_DEBUG_TYPE_POGO && d.SizeOfData > 4)
            {
                pogo = d;
                break;
            }
        }

        if (pogo == null)
        {
            Console.WriteLine();
            Console.WriteLine("No POGO debug entry in this image, so the COMDAT-level section list");
            Console.WriteLine("(.text$mn, .data$zz, ...) is not recoverable from this file. Only images");
            Console.WriteLine("linked with PGO keep that table; without it the on-disk headers describe");
            Console.WriteLine("nothing finer than the merged sections listed below:");
            foreach (var s in pe.Sections)
            {
                Console.WriteLine("  0x" + s.VirtualAddress.ToString("X8") +
                                  "  vsize 0x" + s.VirtualSize.ToString("X8") +
                                  "  " + s.Name);
            }
            return 3;
        }

        // PointerToRawData is the file offset; AddressOfRawData is the mapped RVA.
        // Some linkers leave PointerToRawData at 0, so fall back to translating the RVA.
        long blobOffset = pogo.PointerToRawData != 0
            ? pogo.PointerToRawData
            : pe.RvaToFileOffset(pogo.AddressOfRawData);

        if (blobOffset < 0 || blobOffset + pogo.SizeOfData > pe.Data.Length)
        {
            Console.WriteLine("POGO blob at file offset 0x" + blobOffset.ToString("X") +
                              " (size " + pogo.SizeOfData + ") lies outside the file.");
            return 3;
        }

        var blob = new byte[pogo.SizeOfData];
        Array.Copy(pe.Data, blobOffset, blob, 0, blob.Length);

        uint signature = U32(blob, 0);
        Console.WriteLine();
        Console.WriteLine("POGO blob    : file offset 0x" + blobOffset.ToString("X") +
                          ", size " + pogo.SizeOfData +
                          ", signature " + PogoSignatureName(signature));

        string error;
        var entries = ParsePogo(pe, blob, 4, out error);
        if (entries.Count == 0)
        {
            // Tolerate images whose POGO blob has no leading signature DWORD.
            string retryError;
            var retry = ParsePogo(pe, blob, 0, out retryError);
            if (retry.Count > 0)
            {
                entries = retry;
                error = retryError;
            }
        }

        if (error != null)
            Console.WriteLine("Warning: stopped parsing POGO entries - " + error);

        Console.WriteLine("POGO entries : " + entries.Count);
        foreach (var e in entries)
        {
            Console.WriteLine("  0x" + e.Rva.ToString("X8") +
                              "  size 0x" + e.Size.ToString("X8") +
                              "  " + e.Name +
                              "   [" + pe.SectionNameForRva(e.Rva) + "]");
        }

        PogoEntry hit = null;
        int hitIndex = -1;
        for (int i = 0; i < entries.Count; i++)
        {
            if (string.Equals(entries[i].Name, target, StringComparison.Ordinal))
            {
                hit = entries[i];
                hitIndex = i;
                break;
            }
        }

        Console.WriteLine();
        if (hit == null)
        {
            Console.WriteLine("'" + target + "' not present in the POGO section list.");
            return 4;
        }

        // A POGO entry's RVA is already the mapped-image offset, so the loaded
        // address is simply base + RVA regardless of where ASLR puts the module.
        Console.WriteLine(target + " RVA   = 0x" + hit.Rva.ToString("X8"));
        Console.WriteLine(target + " size  = 0x" + hit.Size.ToString("X8"));
        Console.WriteLine(target + " VA    = 0x" + (pe.ImageBase + hit.Rva).ToString("X") + " at the preferred image base");
        Console.WriteLine("Loaded address = <module base> + 0x" + hit.Rva.ToString("X8"));

        long fileOffset = pe.RvaToFileOffset(hit.Rva);
        string hitSection = pe.SectionNameForRva(hit.Rva);
        Console.WriteLine("File offset    = " + (fileOffset < 0 ? "<not file-backed>" : "0x" + fileOffset.ToString("X")) +
                          "  (section " + hitSection + ")");

        // Where the group sits in the layout. The absolute index varies with the
        // module, but the neighbours do not: MSVC orders COMDATs by the text after
        // '$', so a '$zz' group is always the tail of its prefix - for .data that
        // puts it immediately before the .bss groups, i.e. the coldest initialised
        // data in the image.
        int sectionTotal = 0, sectionRank = 0;
        for (int i = 0; i < entries.Count; i++)
        {
            if (pe.SectionNameForRva(entries[i].Rva) != hitSection)
                continue;
            sectionTotal++;
            if (i <= hitIndex)
                sectionRank++;
        }

        Console.WriteLine();
        Console.WriteLine("Position       = POGO entry " + (hitIndex + 1) + " of " + entries.Count +
                          " (" + (entries.Count - hitIndex - 1) + " from the end)");
        Console.WriteLine("                 group " + sectionRank + " of " + sectionTotal +
                          " within section " + hitSection);
        Console.WriteLine("Neighbours     =");
        for (int i = Math.Max(0, hitIndex - 2); i <= Math.Min(entries.Count - 1, hitIndex + 2); i++)
        {
            Console.WriteLine("   " + (i == hitIndex ? "->" : "  ") +
                              " [" + (i + 1).ToString().PadLeft(3) + "] 0x" + entries[i].Rva.ToString("X8") +
                              "  " + entries[i].Name);
        }
        return 0;
    }
}
