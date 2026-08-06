using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;

namespace FindDelegates
{
    internal class Program
    {
        // Directories we probe when resolving dependencies for the reflection-only context.
        static readonly List<string> ProbeDirs = new List<string>();

        static void Main(string[] args)
        {
            // ---- Parse arguments -------------------------------------------------
            string path = null;
            string retSpec = null;
            string paramsSpec = null;
            bool listMode = false;
            bool pinvokeMode = false;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                switch (a.ToLowerInvariant())
                {
                    case "--help":
                    case "-h":
                    case "/?":
                        PrintHelp();
                        return;
                    case "--list":
                    case "-l":
                        listMode = true;
                        break;
                    case "--pinvoke":
                        pinvokeMode = true;
                        break;
                    case "--path":
                    case "-p":
                        path = NextArg(args, ref i);
                        break;
                    case "--return":
                    case "--ret":
                    case "-r":
                        retSpec = NextArg(args, ref i);
                        break;
                    case "--params":
                    case "--param":
                        paramsSpec = NextArg(args, ref i);
                        break;
                    default:
                        // First bare (non-flag) value is treated as the path, for
                        // backward compatibility with the old single-argument usage.
                        if (path == null && !a.StartsWith("-"))
                            path = a;
                        else
                            Console.Error.WriteLine($"Ignoring unknown argument: {a}");
                        break;
                }
            }

            // Target signature (defaults to IntPtr (IntPtr, string)).
            string wantReturn = Normalize(retSpec ?? "IntPtr");
            string[] wantParams = ParseParams(paramsSpec ?? "IntPtr,string");

            // ---- Resolve the GAC root -------------------------------------------
            string windir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            string gacRoot = path ?? Path.Combine(windir, "Microsoft.NET", "assembly", "GAC_64");

            if (!Directory.Exists(gacRoot))
            {
                Console.Error.WriteLine($"GAC directory not found: {gacRoot}");
                return;
            }

            // ---- Set up reflection-only dependency resolution -------------------
            ProbeDirs.Add(Path.Combine(windir, "Microsoft.NET", "assembly", "GAC_64"));
            ProbeDirs.Add(Path.Combine(windir, "Microsoft.NET", "assembly", "GAC_MSIL"));
            ProbeDirs.Add(Path.Combine(windir, "Microsoft.NET", "assembly", "GAC_32"));
            ProbeDirs.Add(Path.Combine(windir, "assembly", "GAC_64"));
            ProbeDirs.Add(Path.Combine(windir, "assembly", "GAC_MSIL"));
            ProbeDirs.Add(RuntimeEnvironment());
            AppDomain.CurrentDomain.ReflectionOnlyAssemblyResolve += OnReflectionOnlyResolve;

            if (pinvokeMode)
                RunPinvoke(gacRoot);
            else if (listMode)
                RunList(gacRoot);
            else
                RunMatch(gacRoot, wantReturn, wantParams);
        }

        // ---- Match mode: find delegates with the requested signature ------------
        static void RunMatch(string gacRoot, string wantReturn, string[] wantParams)
        {
            Console.WriteLine($"Scanning {gacRoot} for delegates: {SignatureText(wantReturn, wantParams)}");
            Console.WriteLine();

            int matchCount = 0, delegateCount = 0, fileCount = 0;

            foreach (var file in Directory.EnumerateFiles(gacRoot, "*.dll", SearchOption.AllDirectories))
            {
                fileCount++;
                Console.WriteLine(file);

                Assembly asm = TryLoad(file);
                if (asm == null) continue;
                if (!IsSixtyFourBitCompatible(asm))
                {
                    Console.WriteLine("  Skipped (not 64-bit compatible).");
                    continue;
                }

                int delegatesInFile = 0, matchesInFile = 0;
                foreach (var del in GetDelegateTypes(asm))
                {
                    delegatesInFile++;
                    delegateCount++;
                    try
                    {
                        MethodInfo invoke = del.GetMethod("Invoke");
                        if (invoke == null) continue;

                        if (invoke.ReturnType.FullName != wantReturn) continue;

                        var ps = invoke.GetParameters();
                        if (ps.Length != wantParams.Length) continue;

                        bool ok = true;
                        for (int i = 0; i < ps.Length; i++)
                        {
                            if (ps[i].ParameterType.FullName != wantParams[i]) { ok = false; break; }
                        }
                        if (!ok) continue;

                        matchCount++;
                        matchesInFile++;
                        Console.WriteLine($"  >>> MATCH: {del.FullName}");
                        Console.WriteLine($"    Assembly:  {asm.FullName}");
                        Console.WriteLine($"    Signature: {InvokeSignature(invoke)}");
                    }
                    catch (Exception ex)
                    {
                        Console.WriteLine($"  (skipped {SafeName(del)}: {ex.GetType().Name})");
                    }
                }

                Console.WriteLine($"  {delegatesInFile} delegate(s) found; {matchesInFile} match the target signature.");
            }

            Console.WriteLine();
            Console.WriteLine($"Done. Scanned {fileCount} file(s); {delegateCount} total delegate(s); " +
                              $"{matchCount} match {SignatureText(wantReturn, wantParams)}.");
        }

        // ---- List mode: tally every delegate signature that exists --------------
        static void RunList(string gacRoot)
        {
            Console.WriteLine($"Listing all delegate signatures under {gacRoot}");
            Console.WriteLine();

            var freq = new Dictionary<string, int>();
            var example = new Dictionary<string, string>();
            int delegateCount = 0, fileCount = 0;

            foreach (var file in Directory.EnumerateFiles(gacRoot, "*.dll", SearchOption.AllDirectories))
            {
                fileCount++;
                Assembly asm = TryLoad(file);
                if (asm == null || !IsSixtyFourBitCompatible(asm)) continue;

                foreach (var del in GetDelegateTypes(asm))
                {
                    try
                    {
                        MethodInfo invoke = del.GetMethod("Invoke");
                        if (invoke == null) continue;

                        string sig = InvokeSignature(invoke);
                        delegateCount++;
                        freq.TryGetValue(sig, out int c);
                        freq[sig] = c + 1;
                        if (!example.ContainsKey(sig))
                            example[sig] = del.FullName;
                    }
                    catch { /* unresolved signature; skip */ }
                }
            }

            Console.WriteLine($"{"Count",6}  Signature   (example delegate)");
            Console.WriteLine(new string('-', 70));
            foreach (var kv in freq.OrderByDescending(k => k.Value).ThenBy(k => k.Key))
            {
                Console.WriteLine($"{kv.Value,6}  {kv.Key}");
                Console.WriteLine($"{"",6}    e.g. {example[kv.Key]}");
            }

            Console.WriteLine();
            Console.WriteLine($"Done. Scanned {fileCount} file(s); {delegateCount} delegate(s); " +
                              $"{freq.Count} distinct signature(s).");
        }

        // ---- P/Invoke mode: find methods that call native code ------------------
        static void RunPinvoke(string gacRoot)
        {
            Console.WriteLine($"Scanning {gacRoot} for P/Invoke (native) methods");
            Console.WriteLine();

            const BindingFlags All = BindingFlags.Public | BindingFlags.NonPublic |
                                     BindingFlags.Static | BindingFlags.Instance |
                                     BindingFlags.DeclaredOnly;

            int fileCount = 0, pinvokeTotal = 0, assembliesWithPinvoke = 0;

            foreach (var file in Directory.EnumerateFiles(gacRoot, "*.dll", SearchOption.AllDirectories))
            {
                fileCount++;
                Console.WriteLine(file);

                Assembly asm = TryLoad(file);
                if (asm == null) continue;
                if (!IsSixtyFourBitCompatible(asm))
                {
                    Console.WriteLine("  Skipped (not 64-bit compatible).");
                    continue;
                }

                int inFile = 0;
                foreach (var t in GetAllTypes(asm))
                {
                    MethodInfo[] methods;
                    try { methods = t.GetMethods(All); }
                    catch { continue; }

                    foreach (var m in methods)
                    {
                        try
                        {
                            // The definitive marker: the PInvokeImpl bit on the method.
                            if ((m.Attributes & MethodAttributes.PinvokeImpl) == 0)
                                continue;

                            inFile++;
                            pinvokeTotal++;

                            // Try to recover the target DLL / entry point. DllImport is a
                            // pseudo-attribute (ImplMap), so this may be empty under a
                            // reflection-only load.
                            string import = ReadDllImport(m);
                            Console.WriteLine($"  P/Invoke: {t.FullName}.{m.Name}  ->  {import}");
                        }
                        catch (Exception ex)
                        {
                            Console.WriteLine($"  (skipped {SafeName(t)}.{m?.Name}: {ex.GetType().Name})");
                        }
                    }
                }

                if (inFile == 0)
                    Console.WriteLine("  No P/Invoke methods.");
                else
                    assembliesWithPinvoke++;
            }

            Console.WriteLine();
            Console.WriteLine($"Done. Scanned {fileCount} file(s); {assembliesWithPinvoke} assembly(ies) " +
                              $"use P/Invoke; {pinvokeTotal} native method(s) total.");
        }

        // Best-effort extraction of DllImport details via CustomAttributeData.
        // Under a reflection-only load the ImplMap pseudo-attribute is often not
        // surfaced, in which case this returns "(DllImport details unavailable...)".
        static string ReadDllImport(MethodInfo m)
        {
            try
            {
                foreach (var cad in m.GetCustomAttributesData())
                {
                    if (cad.AttributeType.FullName != "System.Runtime.InteropServices.DllImportAttribute")
                        continue;

                    string dll = cad.ConstructorArguments.Count > 0
                        ? cad.ConstructorArguments[0].Value?.ToString()
                        : null;
                    string entry = null;
                    foreach (var na in cad.NamedArguments)
                        if (na.MemberInfo.Name == "EntryPoint")
                            entry = na.TypedValue.Value?.ToString();

                    return entry != null ? $"{dll}!{entry}" : $"{dll}!{m.Name}";
                }
            }
            catch { /* ignore */ }

            return "(DllImport details unavailable in reflection-only load)";
        }

        // Every type in the assembly (delegates and non-delegates), fault-tolerant.
        static IEnumerable<Type> GetAllTypes(Assembly asm)
        {
            Type[] types;
            try { types = asm.GetTypes(); }
            catch (ReflectionTypeLoadException ex) { types = ex.Types.Where(t => t != null).ToArray(); }
            catch { yield break; }

            foreach (var t in types)
                if (t != null) yield return t;
        }

        // ---- Helpers ---------------------------------------------------------

        static Assembly TryLoad(string file)
        {
            try
            {
                return Assembly.ReflectionOnlyLoadFrom(file);
            }
            catch (Exception ex)
            {
                Console.WriteLine($"  Skipped (load failed): {ex.GetType().Name}: {ex.Message}");
                return null;
            }
        }

        // Human-readable signature of an Invoke method, e.g. "IntPtr (IntPtr, String)".
        static string InvokeSignature(MethodInfo invoke)
        {
            string ret = Display(invoke.ReturnType.FullName ?? invoke.ReturnType.Name);
            var ps = invoke.GetParameters().Select(p => Display(p.ParameterType.FullName ?? p.ParameterType.Name));
            return $"{ret} ({string.Join(", ", ps)})";
        }

        static string SignatureText(string wantReturn, string[] wantParams)
        {
            return $"{Display(wantReturn)} ({string.Join(", ", wantParams.Select(Display))})";
        }

        // Strip the "System." prefix for readability.
        static string Display(string fullName)
        {
            if (string.IsNullOrEmpty(fullName)) return fullName;
            return fullName.StartsWith("System.") && !fullName.Substring(7).Contains(".")
                ? fullName.Substring(7)
                : fullName;
        }

        // Turn a friendly type name (int, string, IntPtr, void, ...) into a FullName.
        static string Normalize(string t)
        {
            if (string.IsNullOrWhiteSpace(t)) return t;
            t = t.Trim();
            switch (t.ToLowerInvariant())
            {
                case "void": return "System.Void";
                case "intptr": return "System.IntPtr";
                case "uintptr": return "System.UIntPtr";
                case "string": return "System.String";
                case "object": return "System.Object";
                case "bool": case "boolean": return "System.Boolean";
                case "byte": return "System.Byte";
                case "sbyte": return "System.SByte";
                case "char": return "System.Char";
                case "short": case "int16": return "System.Int16";
                case "ushort": case "uint16": return "System.UInt16";
                case "int": case "int32": return "System.Int32";
                case "uint": case "uint32": return "System.UInt32";
                case "long": case "int64": return "System.Int64";
                case "ulong": case "uint64": return "System.UInt64";
                case "float": case "single": return "System.Single";
                case "double": return "System.Double";
                case "decimal": return "System.Decimal";
            }
            return t.Contains(".") ? t : "System." + t;
        }

        static string[] ParseParams(string spec)
        {
            if (spec == null) return new string[0];
            spec = spec.Trim();
            if (spec.Length == 0 ||
                spec.Equals("none", StringComparison.OrdinalIgnoreCase) ||
                spec.Equals("void", StringComparison.OrdinalIgnoreCase))
                return new string[0];

            return spec.Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries)
                       .Select(s => Normalize(s))
                       .ToArray();
        }

        static string NextArg(string[] args, ref int i)
        {
            if (i + 1 >= args.Length)
            {
                Console.Error.WriteLine($"Missing value after {args[i]}");
                return null;
            }
            return args[++i];
        }

        static void PrintHelp()
        {
            Console.WriteLine("FindDelegates - scan a GAC (or any folder) for delegates by signature.");
            Console.WriteLine();
            Console.WriteLine("Usage:");
            Console.WriteLine("  FindDelegates.exe [path] [--return TYPE] [--params T1,T2,...] [--list]");
            Console.WriteLine();
            Console.WriteLine("Options:");
            Console.WriteLine("  path, --path PATH   Directory to scan (default: x64 GAC_64).");
            Console.WriteLine("  --return, --ret T   Delegate return type (default: IntPtr).");
            Console.WriteLine("  --params T1,T2      Delegate parameter types (default: IntPtr,string).");
            Console.WriteLine("                      Use 'none' for parameterless delegates.");
            Console.WriteLine("  --list, -l          List all delegate signatures found (with counts).");
            Console.WriteLine("  --pinvoke           List methods that call native code via P/Invoke.");
            Console.WriteLine("  --help, -h          Show this help.");
            Console.WriteLine();
            Console.WriteLine("Type names accept C# keywords (int, string, void) or full names");
            Console.WriteLine("(System.EventArgs). Examples:");
            Console.WriteLine("  FindDelegates.exe                       (default IntPtr (IntPtr, string))");
            Console.WriteLine("  FindDelegates.exe --list");
            Console.WriteLine("  FindDelegates.exe --return void --params object,System.EventArgs");
            Console.WriteLine("  FindDelegates.exe \"C:\\Windows\\Microsoft.NET\\assembly\\GAC_MSIL\"");
        }

        // Resolve dependencies for the reflection-only context on demand.
        static Assembly OnReflectionOnlyResolve(object sender, ResolveEventArgs e)
        {
            try { return Assembly.ReflectionOnlyLoad(e.Name); }
            catch { /* fall through to file probing */ }

            string simpleName = new AssemblyName(e.Name).Name;
            foreach (var dir in ProbeDirs)
            {
                if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir)) continue;
                try
                {
                    foreach (var candidate in Directory.EnumerateFiles(dir, simpleName + ".dll", SearchOption.AllDirectories))
                    {
                        try { return Assembly.ReflectionOnlyLoadFrom(candidate); }
                        catch { /* try next candidate */ }
                    }
                }
                catch { /* unreadable dir, try next */ }
            }
            return null;
        }

        static string RuntimeEnvironment()
        {
            try { return System.Runtime.InteropServices.RuntimeEnvironment.GetRuntimeDirectory(); }
            catch { return null; }
        }

        // Enumerate delegate types in an assembly, tolerating types that fail to load.
        static IEnumerable<Type> GetDelegateTypes(Assembly asm)
        {
            Type[] types;
            try
            {
                types = asm.GetTypes();
            }
            catch (ReflectionTypeLoadException ex)
            {
                types = ex.Types.Where(t => t != null).ToArray();
            }
            catch
            {
                yield break;
            }

            foreach (var t in types)
            {
                bool isDelegate;
                try
                {
                    isDelegate = t.IsSubclassOf(typeof(MulticastDelegate)) &&
                                 t != typeof(MulticastDelegate) &&
                                 t != typeof(Delegate);
                }
                catch
                {
                    isDelegate = false;
                }
                if (isDelegate) yield return t;
            }
        }

        static string SafeName(Type t)
        {
            try { return t.FullName; }
            catch { return "<unknown>"; }
        }

        // True if the assembly can run in a 64-bit process (x64 or AnyCPU).
        static bool IsSixtyFourBitCompatible(Assembly asm)
        {
            try
            {
                asm.ManifestModule.GetPEKind(out PortableExecutableKinds peKind, out ImageFileMachine machine);
                if (machine == ImageFileMachine.AMD64 || machine == ImageFileMachine.IA64) return true;
                if (machine == ImageFileMachine.I386 &&
                    (peKind & PortableExecutableKinds.Required32Bit) == 0) return true;
                return false;
            }
            catch
            {
                return true;
            }
        }
    }
}
