using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

// Reads the PE linker timestamp (IMAGE_FILE_HEADER.TimeDateStamp) from a module
// as it is mapped in THIS process's address space - i.e. dynamically, from the
// live image rather than the file on disk. Pair it with find_pe_timestamp.py
// (which reads the same field off disk) to confirm the two agree.
//
//   TimestampProbe.exe [module]
//
// `module` is a loaded module name (default "clr.dll") or a path to a DLL. If a
// given path isn't already mapped, it is LoadLibrary'd first so its header can be
// read. clr.dll is always present in a .NET Framework host, so the default needs
// no argument.
class Program
{
    [DllImport("kernel32", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr LoadLibrary(string path);

    static int Main(string[] args)
    {
        string target = args.Length > 0 ? args[0] : "clr.dll";

        ProcessModule mod = Find(target);
        if (mod == null && File.Exists(target))
        {
            // Not mapped yet - map it so its in-memory header is readable.
            if (LoadLibrary(Path.GetFullPath(target)) == IntPtr.Zero)
            {
                Console.Error.WriteLine($"LoadLibrary('{target}') failed: {Marshal.GetLastWin32Error()}");
                return 1;
            }
            mod = Find(target);
        }
        if (mod == null)
        {
            Console.Error.WriteLine($"module '{target}' is not loaded in this process (PID {Process.GetCurrentProcess().Id}).");
            return 1;
        }

        long baseAddr = mod.BaseAddress.ToInt64();

        // Walk the mapped headers: MZ -> e_lfanew -> "PE\0\0" -> IMAGE_FILE_HEADER.
        if ((ushort)Marshal.ReadInt16(new IntPtr(baseAddr)) != 0x5A4D)
        {
            Console.Error.WriteLine("mapped image does not start with 'MZ'.");
            return 2;
        }
        int e_lfanew = Marshal.ReadInt32(new IntPtr(baseAddr + 0x3C));
        long ntHeaders = baseAddr + e_lfanew;
        if ((uint)Marshal.ReadInt32(new IntPtr(ntHeaders)) != 0x00004550)
        {
            Console.Error.WriteLine("bad PE signature in mapped image.");
            return 2;
        }

        // IMAGE_FILE_HEADER follows the 4-byte signature; its layout is
        //   Machine(2) NumberOfSections(2) TimeDateStamp(4) ...
        long fileHeader = ntHeaders + 4;
        uint stamp = (uint)Marshal.ReadInt32(new IntPtr(fileHeader + 4));
        var dt = DateTimeOffset.FromUnixTimeSeconds(stamp).UtcDateTime;

        // Version strings come from the file's VERSIONINFO resource, keyed off the
        // path the loader actually mapped (mod.FileName), not a hard-coded name.
        var ver = FileVersionInfo.GetVersionInfo(mod.FileName);

        Console.WriteLine($"pid: {Process.GetCurrentProcess().Id} ({(Environment.Is64BitProcess ? "x64" : "x86")})");
        Console.WriteLine($"module: {mod.FileName}");
        Console.WriteLine($"base: 0x{baseAddr:X}");
        Console.WriteLine($"TimeDateStamp: 0x{stamp:X8}  ->  {dt:yyyy-MM-dd HH:mm:ss} UTC");
        Console.WriteLine($"FileVersion: {ver.FileVersion ?? "<none>"}");
        Console.WriteLine($"ProductVersion: {ver.ProductVersion ?? "<none>"}");
        return 0;
    }

    static ProcessModule Find(string target)
    {
        string wantName = Path.GetFileName(target);
        foreach (ProcessModule m in Process.GetCurrentProcess().Modules)
        {
            if (string.Equals(m.ModuleName, wantName, StringComparison.OrdinalIgnoreCase))
                return m;
        }
        return null;
    }
}
