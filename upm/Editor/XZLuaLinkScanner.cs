#if UNITY_2022_3_OR_NEWER && !XLUA_GENERAL
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security;
using System.Security.Cryptography;
using System.Text;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEditor.Compilation;
using UnityEditor.UnityLinker;
using UnityEngine;
using Debug = UnityEngine.Debug;

namespace CSObjectWrapEditor
{
    [Serializable]
    public sealed class XZLuaScanHit
    {
        public string assembly;
        public string fullName;
        public string linkFullName;
        public bool alreadyConfigured;
        public string firstLocation;
        public int referenceCount;
    }

    [Serializable]
    public sealed class XZLuaUnresolvedRef
    {
        public string chain;
        public string location;
    }

    [Serializable]
    public sealed class XZLuaLinkScanReport
    {
        public string mode;
        public int scannedFiles;
        public int totalChains;
        public int resolvedTypes;
        public int alreadyConfiguredTypes;
        public int additionalPreservedTypes;
        public int unresolvedCount;
        public double elapsedMs;
        public string xmlPath;
        public XZLuaScanHit[] hits;
        public XZLuaUnresolvedRef[] unresolved;
        public string generatedXml;
    }

    /// <summary>
    /// Scans Lua scripts for static CS.* references using a structured container/scope
    /// stack frontend (Lua 5.3 RHS-before-LHS evaluation, table/block isolation,
    /// multi-variable assignments, repeat..until &amp; for scoping, _G/_ENV.CS, nested '+',
    /// and balanced-bracket closed generics), resolves Player types (including
    /// #if !UNITY_EDITOR Player DLL metadata) without touching Generator/LuaEnv,
    /// and feeds incremental ignoreIfMissing="1" rules to UnityLinker.
    /// </summary>
    public static class XZLuaLinkScanner
    {
        const string LibraryDir = "Library/XZLua";
        const string LibraryXmlRel = "Library/XZLua/link.lua-scan.xml";
        const string LibraryReportRel = "Library/XZLua/lua-scan-report.json";
        const string AssetsXmlRel = "Assets/XZLuaGenerated/LuaScan/link.xml";
        const string OwnedHeaderPrefix = "<!-- XZLua Lua-Scan Link ";

        enum TokKind
        {
            Ident, String, Number, Dot, Colon, DoubleColon, Equals, Comma, Semi,
            LBracket, RBracket, LBrace, RBrace, LParen, RParen,
            Op,
            KeywordLocal, KeywordFunction, KeywordDo, KeywordThen,
            KeywordRepeat, KeywordEnd, KeywordUntil, KeywordElse,
            KeywordElseIf, KeywordFor, KeywordIn, KeywordGoto,
            KeywordIf, KeywordWhile, KeywordReturn, KeywordBreak,
            KeywordAnd, KeywordOr, KeywordNot,
            Other
        }

        enum ContainerKind
        {
            Block,
            Table
        }

        enum ScopeKind
        {
            Root,
            Block,
            Function
        }

        readonly struct Token
        {
            public readonly TokKind Kind;
            public readonly string Text;
            public readonly int Line;

            public Token(TokKind kind, string text, int line)
            {
                Kind = kind;
                Text = text;
                Line = line;
            }
        }

        readonly struct TypeRecord : IEquatable<TypeRecord>
        {
            public readonly string AssemblyName;
            public readonly string FullName;
            public readonly string LinkFullName;

            public TypeRecord(string assemblyName, string fullName)
            {
                AssemblyName = assemblyName;
                FullName = fullName;
                LinkFullName = fullName.Replace('+', '/');
            }

            public bool Equals(TypeRecord other) =>
                string.Equals(AssemblyName, other.AssemblyName, StringComparison.Ordinal) &&
                string.Equals(FullName, other.FullName, StringComparison.Ordinal);

            public override bool Equals(object obj) => obj is TypeRecord r && Equals(r);

            public override int GetHashCode()
            {
                unchecked
                {
                    int h = StringComparer.Ordinal.GetHashCode(AssemblyName ?? string.Empty);
                    return (h * 397) ^ StringComparer.Ordinal.GetHashCode(FullName ?? string.Empty);
                }
            }
        }

        /// <summary>
        /// Zero-dependency ECMA-335 PE/CLI metadata reader that extracts public &amp; nested-public
        /// TypeDef full names directly from Player DLLs without loading them into the Editor AppDomain.
        /// Discovers #if !UNITY_EDITOR and Player-only precompiled DLL types cleanly.
        /// </summary>
        static class PeTypeDefReader
        {
            public static List<string> ReadVisibleTypeFullNames(string dllPath)
            {
                var result = new List<string>();
                byte[] data;
                try { data = File.ReadAllBytes(dllPath); }
                catch { return result; }
                if (data.Length < 0x80 || data[0] != (byte)'M' || data[1] != (byte)'Z')
                    return result;

                int peOff = ReadInt32(data, 0x3C);
                if (peOff <= 0 || peOff + 24 > data.Length ||
                    data[peOff] != (byte)'P' || data[peOff + 1] != (byte)'E' ||
                    data[peOff + 2] != 0 || data[peOff + 3] != 0)
                    return result;

                ushort numSections = ReadUInt16(data, peOff + 6);
                ushort optSize = ReadUInt16(data, peOff + 20);
                int optOff = peOff + 24;
                if (optOff + optSize > data.Length || optSize < 0x60) return result;
                ushort magic = ReadUInt16(data, optOff);
                int ddOff;
                if (magic == 0x10B) ddOff = optOff + 96;      // PE32
                else if (magic == 0x20B) ddOff = optOff + 112; // PE32+
                else return result;

                int cliDirOff = ddOff + 14 * 8;
                if (cliDirOff + 8 > optOff + optSize) return result;
                uint cliRva = ReadUInt32(data, cliDirOff);
                uint cliSize = ReadUInt32(data, cliDirOff + 4);
                if (cliRva == 0 || cliSize < 16) return result;

                int secTableOff = optOff + optSize;
                if (secTableOff + numSections * 40 > data.Length) return result;

                int RvaToOff(uint rva)
                {
                    for (int s = 0; s < numSections; ++s)
                    {
                        int so = secTableOff + s * 40;
                        uint vSize = ReadUInt32(data, so + 8);
                        uint vAddr = ReadUInt32(data, so + 12);
                        uint rawSize = ReadUInt32(data, so + 16);
                        uint rawPtr = ReadUInt32(data, so + 20);
                        uint span = Math.Max(vSize, rawSize);
                        if (rva >= vAddr && rva < vAddr + span)
                        {
                            long off = rawPtr + (long)(rva - vAddr);
                            return (off >= 0 && off < data.Length) ? (int)off : -1;
                        }
                    }
                    return -1;
                }

                int cliOff = RvaToOff(cliRva);
                if (cliOff < 0 || cliOff + 16 > data.Length) return result;
                uint metaRva = ReadUInt32(data, cliOff + 8);
                uint metaSize = ReadUInt32(data, cliOff + 12);
                int metaOff = RvaToOff(metaRva);
                if (metaOff < 0 || metaSize < 16 || metaOff + metaSize > data.Length) return result;
                if (ReadUInt32(data, metaOff) != 0x424A5342u) return result; // 'BSJB'

                int verLen = ReadInt32(data, metaOff + 12);
                if (verLen < 0 || metaOff + 16 + verLen + 4 > data.Length) return result;
                int streamsOff = metaOff + 16 + ((verLen + 3) & ~3);
                ushort streamCount = ReadUInt16(data, streamsOff + 2);
                int cur = streamsOff + 4;

                int tildeOff = -1, tildeSize = 0;
                int strOff = -1, strSize = 0;
                for (int s = 0; s < streamCount; ++s)
                {
                    if (cur + 8 > data.Length) return result;
                    uint sOff = ReadUInt32(data, cur);
                    uint sSize = ReadUInt32(data, cur + 4);
                    int nameStart = cur + 8;
                    int nameEnd = nameStart;
                    while (nameEnd < data.Length && data[nameEnd] != 0) ++nameEnd;
                    string sName = Encoding.ASCII.GetString(data, nameStart, nameEnd - nameStart);
                    cur = metaOff + ((((nameEnd + 1) - metaOff) + 3) & ~3);
                    if (sName == "#~" || sName == "#-")
                    {
                        tildeOff = metaOff + (int)sOff;
                        tildeSize = (int)sSize;
                    }
                    else if (sName == "#Strings")
                    {
                        strOff = metaOff + (int)sOff;
                        strSize = (int)sSize;
                    }
                }
                if (tildeOff < 0 || strOff < 0 || tildeOff + 24 > data.Length ||
                    tildeOff + tildeSize > data.Length || strOff + strSize > data.Length)
                    return result;

                byte heapSizes = data[tildeOff + 6];
                int strIdxSize = (heapSizes & 0x01) != 0 ? 4 : 2;
                int guidIdxSize = (heapSizes & 0x02) != 0 ? 4 : 2;
                int blobIdxSize = (heapSizes & 0x04) != 0 ? 4 : 2;
                ulong validMask = ReadUInt64(data, tildeOff + 8);

                var rowCounts = new uint[64];
                int p = tildeOff + 24;
                for (int t = 0; t < 64; ++t)
                {
                    if (((validMask >> t) & 1UL) != 0)
                    {
                        if (p + 4 > tildeOff + tildeSize) return result;
                        rowCounts[t] = ReadUInt32(data, p);
                        p += 4;
                    }
                }
                if ((heapSizes & 0x40) != 0)
                {
                    if (p + 4 > tildeOff + tildeSize) return result;
                    p += 4; // ECMA-335 #- uncompressed ExtraData uint32
                }

                uint typeDefCount = rowCounts[0x02];
                if (typeDefCount == 0 || typeDefCount > 1000000) return result;

                int SimpleIdx(int tbl) => rowCounts[tbl] < 65536 ? 2 : 4;
                int CodedIdx(int tagBits, params int[] tbls)
                {
                    uint max = 0;
                    for (int k = 0; k < tbls.Length; ++k)
                        if (rowCounts[tbls[k]] > max) max = rowCounts[tbls[k]];
                    return max < (1u << (16 - tagBits)) ? 2 : 4;
                }

                int typeDefOrRef = CodedIdx(2, 0x02, 0x01, 0x1B);
                int resolutionScope = CodedIdx(2, 0x00, 0x1A, 0x23, 0x01);

                // Table 0x00: Module
                int modRowSize = 2 + strIdxSize + guidIdxSize * 3;
                // Table 0x01: TypeRef
                int typeRefRowSize = resolutionScope + strIdxSize * 2;
                // Table 0x02: TypeDef (Flags:4, Name:str, Namespace:str, Extends:TypeDefOrRef, FieldList:Field, MethodList:MethodDef)
                int typeDefRowSize = 4 + strIdxSize * 2 + typeDefOrRef + SimpleIdx(0x04) + SimpleIdx(0x06);

                long typeDefStart = p + (long)rowCounts[0x00] * modRowSize + (long)rowCounts[0x01] * typeRefRowSize;
                long typeDefEnd = typeDefStart + (long)typeDefCount * typeDefRowSize;
                if (typeDefStart < 0 || typeDefEnd > tildeOff + tildeSize) return result;

                // Locate Table 0x29 (NestedClass) if present so nested public types resolve full Outer+Inner names.
                var nestedParents = new Dictionary<uint, uint>();
                if (rowCounts[0x29] > 0 && rowCounts[0x29] <= 500000)
                {
                    long tblOff = p;
                    if (TryComputeTableOffset(p, rowCounts, strIdxSize, guidIdxSize, blobIdxSize, 0x29, out tblOff))
                    {
                        int tdIdx = SimpleIdx(0x02);
                        int ncRowSize = tdIdx * 2;
                        if (tblOff >= p && tblOff + (long)rowCounts[0x29] * ncRowSize <= tildeOff + tildeSize)
                        {
                            for (uint r = 0; r < rowCounts[0x29]; ++r)
                            {
                                int ro = (int)(tblOff + r * ncRowSize);
                                uint nested = tdIdx == 2 ? ReadUInt16(data, ro) : ReadUInt32(data, ro);
                                uint enclosing = tdIdx == 2 ? ReadUInt16(data, ro + tdIdx) : ReadUInt32(data, ro + tdIdx);
                                nestedParents[nested] = enclosing;
                            }
                        }
                    }
                }

                string ReadHeapStr(uint idx)
                {
                    if (idx == 0 || (int)idx >= strSize) return string.Empty;
                    int s = strOff + (int)idx;
                    int e = s;
                    int lim = strOff + strSize;
                    while (e < lim && data[e] != 0) ++e;
                    return Encoding.UTF8.GetString(data, s, e - s);
                }

                var flagsArr = new uint[typeDefCount + 1];
                var nameArr = new string[typeDefCount + 1];
                var nsArr = new string[typeDefCount + 1];

                for (uint row = 1; row <= typeDefCount; ++row)
                {
                    int ro = (int)(typeDefStart + (long)(row - 1) * typeDefRowSize);
                    uint flags = ReadUInt32(data, ro);
                    uint nameIdx = strIdxSize == 2 ? ReadUInt16(data, ro + 4) : ReadUInt32(data, ro + 4);
                    uint nsIdx = strIdxSize == 2 ? ReadUInt16(data, ro + 4 + strIdxSize) : ReadUInt32(data, ro + 4 + strIdxSize);
                    flagsArr[row] = flags;
                    nameArr[row] = ReadHeapStr(nameIdx);
                    nsArr[row] = ReadHeapStr(nsIdx);
                }

                for (uint row = 1; row <= typeDefCount; ++row)
                {
                    uint vis = flagsArr[row] & 0x07u;
                    string name = nameArr[row];
                    if (string.IsNullOrEmpty(name) || name == "<Module>" || name.Contains("<")) continue;

                    if (vis == 0x01u) // Public top-level
                    {
                        string ns = nsArr[row];
                        result.Add(string.IsNullOrEmpty(ns) ? name : ns + "." + name);
                    }
                    else if (vis == 0x02u && nestedParents.Count > 0) // NestedPublic
                    {
                        var chain = new List<string> { name };
                        uint curRow = row;
                        bool visible = true;
                        int guard = 0;
                        while (nestedParents.TryGetValue(curRow, out uint parent) && parent >= 1 && parent <= typeDefCount && ++guard < 32)
                        {
                            uint pvis = flagsArr[parent] & 0x07u;
                            if (pvis != 0x01u && pvis != 0x02u) { visible = false; break; }
                            chain.Add(nameArr[parent]);
                            curRow = parent;
                            if (pvis == 0x01u) break;
                        }
                        if (!visible || (flagsArr[curRow] & 0x07u) != 0x01u) continue;
                        chain.Reverse();
                        string ns = nsArr[curRow];
                        string joined = string.Join("+", chain);
                        result.Add(string.IsNullOrEmpty(ns) ? joined : ns + "." + joined);
                    }
                }
                return result;
            }

            static bool TryComputeTableOffset(int tablesStart, uint[] rc, int strS, int guidS, int blobS, int targetTable, out long offset)
            {
                int S(int t) => rc[t] < 65536 ? 2 : 4;
                int C(int bits, params int[] ts)
                {
                    uint m = 0;
                    for (int k = 0; k < ts.Length; ++k) if (rc[ts[k]] > m) m = rc[ts[k]];
                    return m < (1u << (16 - bits)) ? 2 : 4;
                }
                int typeDefOrRef = C(2, 0x02, 0x01, 0x1B);
                int hasConstant = C(2, 0x04, 0x08, 0x17);
                int hasCustomAttr = C(5, 0x06, 0x04, 0x01, 0x02, 0x08, 0x09, 0x0A, 0x00, 0x0E, 0x17, 0x14, 0x11, 0x1A, 0x1B, 0x20, 0x23, 0x26, 0x27, 0x28, 0x2A, 0x2C, 0x2B);
                int hasFieldMarshal = C(1, 0x04, 0x08);
                int hasDeclSecurity = C(2, 0x02, 0x06, 0x20);
                int memberRefParent = C(3, 0x02, 0x01, 0x1A, 0x06, 0x1B);
                int hasSemantics = C(1, 0x14, 0x17);
                int methodDefOrRef = C(1, 0x06, 0x0A);
                int memberForwarded = C(1, 0x04, 0x06);
                int implementation = C(2, 0x26, 0x23, 0x27);
                int customAttrType = C(3, 0x06, 0x0A);
                int resolutionScope = C(2, 0x00, 0x1A, 0x23, 0x01);

                long pos = tablesStart;
                for (int t = 0; t < targetTable; ++t)
                {
                    if (rc[t] == 0) continue;
                    int rowSize;
                    switch (t)
                    {
                        case 0x00: rowSize = 2 + strS + guidS * 3; break;
                        case 0x01: rowSize = resolutionScope + strS * 2; break;
                        case 0x02: rowSize = 4 + strS * 2 + typeDefOrRef + S(0x04) + S(0x06); break;
                        case 0x03: rowSize = S(0x04); break;
                        case 0x04: rowSize = 2 + strS + blobS; break;
                        case 0x05: rowSize = S(0x06); break;
                        case 0x06: rowSize = 4 + 2 + 2 + strS + blobS + S(0x08); break;
                        case 0x07: rowSize = S(0x08); break;
                        case 0x08: rowSize = 2 + 2 + strS; break;
                        case 0x09: rowSize = S(0x02) + typeDefOrRef; break;
                        case 0x0A: rowSize = memberRefParent + strS + blobS; break;
                        case 0x0B: rowSize = 2 + hasConstant + blobS; break;
                        case 0x0C: rowSize = hasCustomAttr + customAttrType + blobS; break;
                        case 0x0D: rowSize = hasFieldMarshal + blobS; break;
                        case 0x0E: rowSize = 2 + hasDeclSecurity + blobS; break;
                        case 0x0F: rowSize = 2 + 4 + S(0x02); break;
                        case 0x10: rowSize = 4 + S(0x04); break;
                        case 0x11: rowSize = blobS; break;
                        case 0x12: rowSize = S(0x02) + S(0x14); break;
                        case 0x13: rowSize = S(0x14); break;
                        case 0x14: rowSize = 2 + strS + typeDefOrRef; break;
                        case 0x15: rowSize = S(0x02) + S(0x17); break;
                        case 0x16: rowSize = S(0x17); break;
                        case 0x17: rowSize = 2 + strS + blobS; break;
                        case 0x18: rowSize = 2 + S(0x06) + hasSemantics; break;
                        case 0x19: rowSize = S(0x02) + methodDefOrRef * 2; break;
                        case 0x1A: rowSize = strS; break;
                        case 0x1B: rowSize = blobS; break;
                        case 0x1C: rowSize = 2 + memberForwarded + strS + S(0x1A); break;
                        case 0x1D: rowSize = 4 + S(0x04); break;
                        case 0x1E: rowSize = 4 + 4; break;
                        case 0x1F: rowSize = 4; break;
                        case 0x20: rowSize = 4 + 8 + 4 + blobS + strS * 2; break;
                        case 0x21: rowSize = 4; break;
                        case 0x22: rowSize = 4 + 4 + 4; break;
                        case 0x23: rowSize = 8 + 4 + blobS + strS * 2 + blobS; break;
                        case 0x24: rowSize = 4 + S(0x23); break;
                        case 0x25: rowSize = 12 + S(0x23); break;
                        case 0x26: rowSize = 4 + strS + blobS; break;
                        case 0x27: rowSize = 4 + 4 + strS * 2 + implementation; break;
                        case 0x28: rowSize = 4 + 4 + strS + implementation; break;
                        default: offset = -1; return false;
                    }
                    pos += (long)rc[t] * rowSize;
                }
                offset = pos;
                return true;
            }

            static ushort ReadUInt16(byte[] b, int o) => (ushort)(b[o] | (b[o + 1] << 8));
            static int ReadInt32(byte[] b, int o) => b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24);
            static uint ReadUInt32(byte[] b, int o) => unchecked((uint)ReadInt32(b, o));
            static ulong ReadUInt64(byte[] b, int o) => (ulong)ReadUInt32(b, o) | ((ulong)ReadUInt32(b, o + 4) << 32);
        }

        sealed class TypeIndex
        {
            public readonly Dictionary<string, List<TypeRecord>> ByDottedName =
                new Dictionary<string, List<TypeRecord>>(StringComparer.Ordinal);
            public readonly HashSet<string> NamespacePrefixes = new HashSet<string>(StringComparer.Ordinal);
            // Valid non-Editor types belonging to OTHER platforms (e.g. AndroidJNIModule during iOS build)
            // so platform-conditional Lua CS.* branches are not falsely flagged as unresolved errors.
            public readonly HashSet<string> OtherPlatformDottedNames = new HashSet<string>(StringComparer.Ordinal);
            public readonly HashSet<string> OtherPlatformNamespaces = new HashSet<string>(StringComparer.Ordinal);

            public static TypeIndex Build(string[] excludePrefixes, HashSet<string> targetPlayerAssemblies, string playerInputDirectory)
            {
                var idx = new TypeIndex();
                var excluded = excludePrefixes ?? Array.Empty<string>();
                HashSet<string> compiledPlayerNames = null;
                HashSet<string> compiledEditorOnlyNames = null;
                try
                {
                    compiledPlayerNames = new HashSet<string>(
                        CompilationPipeline.GetAssemblies(AssembliesType.Player).Select(a => a.name),
                        StringComparer.OrdinalIgnoreCase);
                    compiledEditorOnlyNames = new HashSet<string>(
                        CompilationPipeline.GetAssemblies(AssembliesType.Editor).Select(a => a.name),
                        StringComparer.OrdinalIgnoreCase);
                    compiledEditorOnlyNames.ExceptWith(compiledPlayerNames);
                }
                catch { }

                bool hasTargetSet = targetPlayerAssemblies != null && targetPlayerAssemblies.Count > 0;

                // 1. If UnityLinker provided the exact compiled Player DLL folder, read ECMA-335 TypeDef
                // metadata directly so #if !UNITY_EDITOR and Player-only precompiled DLLs are indexed.
                var parsedPlayerAssemblies = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                if (!string.IsNullOrEmpty(playerInputDirectory) && Directory.Exists(playerInputDirectory))
                {
                    foreach (var dll in Directory.EnumerateFiles(playerInputDirectory, "*.dll", SearchOption.TopDirectoryOnly))
                    {
                        string asmName = Path.GetFileNameWithoutExtension(dll);
                        if (IsEditorOrIgnoredAssembly(asmName)) continue;
                        parsedPlayerAssemblies.Add(asmName);
                        var names = PeTypeDefReader.ReadVisibleTypeFullNames(dll);
                        for (int i = 0; i < names.Count; ++i)
                            idx.RegisterType(asmName, names[i], excluded, isOtherPlatform: false);
                    }
                }

                // 2. Index Editor AppDomain assemblies (active Player assemblies -> ByDottedName;
                // non-Editor assemblies excluded from this target -> OtherPlatformDottedNames).
                // Never merge Editor AppDomain types into ByDottedName for an assembly already
                // parsed from playerInputDirectory, or #if UNITY_EDITOR types leak into Player link.xml!
                foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    if (asm.IsDynamic) continue;
                    string asmName;
                    try { asmName = asm.GetName().Name; }
                    catch { continue; }
                    if (IsEditorOrIgnoredAssembly(asmName)) continue;
                    // Always exclude Editor-only asmdefs BEFORE hasTargetSet/parsedPlayerAssemblies
                    // so custom-named Editor asmdefs never pollute OtherPlatformDottedNames.
                    if (compiledEditorOnlyNames != null && compiledEditorOnlyNames.Contains(asmName))
                        continue;

                    bool isOtherPlatform = false;
                    if (parsedPlayerAssemblies.Contains(asmName))
                    {
                        isOtherPlatform = true;
                    }
                    else if (hasTargetSet)
                    {
                        if (!targetPlayerAssemblies.Contains(asmName))
                            isOtherPlatform = true;
                    }

                    Type[] types;
                    try { types = asm.GetTypes(); }
                    catch (ReflectionTypeLoadException rtle) { types = rtle.Types; }
                    catch { continue; }
                    if (types == null) continue;

                    for (int i = 0; i < types.Length; ++i)
                    {
                        var t = types[i];
                        if (t == null || !t.IsVisible) continue;
                        string full = t.FullName;
                        if (string.IsNullOrEmpty(full) || full.Contains("<")) continue;
                        idx.RegisterType(asmName, full, excluded, isOtherPlatform);
                    }
                }

                return idx;
            }

            void RegisterType(string asmName, string fullName, string[] excluded, bool isOtherPlatform)
            {
                if (string.IsNullOrEmpty(fullName) || fullName.Contains("<")) return;
                if (IsExcludedPrefix(fullName, excluded)) return;

                string dotted = fullName.Replace('+', '.');
                if (isOtherPlatform)
                {
                    OtherPlatformDottedNames.Add(dotted);
                    int tick = dotted.IndexOf('`');
                    if (tick > 0) OtherPlatformDottedNames.Add(StripGenericArity(dotted));
                    AddNamespaces(dotted, OtherPlatformNamespaces);
                    return;
                }

                var rec = new TypeRecord(asmName, fullName);
                Add(dotted, rec);
                int gtick = dotted.IndexOf('`');
                if (gtick > 0)
                    Add(StripGenericArity(dotted), rec);
                AddNamespaces(dotted, NamespacePrefixes);
            }

            static void AddNamespaces(string dotted, HashSet<string> target)
            {
                int dot = dotted.IndexOf('.');
                while (dot > 0)
                {
                    target.Add(dotted.Substring(0, dot));
                    dot = dotted.IndexOf('.', dot + 1);
                }
            }

            void Add(string key, TypeRecord rec)
            {
                if (!ByDottedName.TryGetValue(key, out var list))
                {
                    list = new List<TypeRecord>(1);
                    ByDottedName[key] = list;
                }
                if (!list.Contains(rec)) list.Add(rec);
            }

            public bool IsKnownOtherPlatformChain(string[] chain)
            {
                if (OtherPlatformDottedNames.Count == 0 && OtherPlatformNamespaces.Count == 0) return false;
                for (int len = chain.Length; len >= 1; --len)
                {
                    string candidate = string.Join(".", chain, 0, len);
                    if (OtherPlatformDottedNames.Contains(candidate)) return true;
                }
                return OtherPlatformNamespaces.Contains(string.Join(".", chain));
            }

            static string StripGenericArity(string dotted)
            {
                var sb = new StringBuilder(dotted.Length);
                for (int i = 0; i < dotted.Length; ++i)
                {
                    char c = dotted[i];
                    if (c == '`')
                    {
                        while (i + 1 < dotted.Length && char.IsDigit(dotted[i + 1])) ++i;
                        continue;
                    }
                    sb.Append(c);
                }
                return sb.ToString();
            }

            static bool IsEditorOrIgnoredAssembly(string name)
            {
                if (string.IsNullOrEmpty(name)) return true;
                if (name.StartsWith("UnityEditor", StringComparison.Ordinal)) return true;
                if (name.Equals("XZLua.Editor", StringComparison.Ordinal)) return true;
                if (name.Equals("Assembly-CSharp-Editor", StringComparison.Ordinal)) return true;
                if (name.Equals("Assembly-CSharp-Editor-firstpass", StringComparison.Ordinal)) return true;
                if (name.EndsWith(".Editor", StringComparison.Ordinal)) return true;
                if (name.EndsWith("-Editor", StringComparison.Ordinal)) return true;
                if (name.StartsWith("nunit.", StringComparison.OrdinalIgnoreCase)) return true;
                if (name.StartsWith("UnityEngine.TestRunner", StringComparison.Ordinal)) return true;
                if (name.StartsWith("Unity.Rider.", StringComparison.Ordinal)) return true;
                if (name.StartsWith("Unity.VisualStudio.", StringComparison.Ordinal)) return true;
                if (name.StartsWith("Unity.VSCode.", StringComparison.Ordinal)) return true;
                if (name.StartsWith("Unity.PlasticSCM.", StringComparison.Ordinal)) return true;
                if (name.StartsWith("Unity.CollabProxy.", StringComparison.Ordinal)) return true;
                if (name.StartsWith("Bee.", StringComparison.Ordinal)) return true;
                if (name.StartsWith("ExCSS.", StringComparison.Ordinal)) return true;
                return false;
            }
        }

        internal static bool IsExcludedPrefix(string name, string[] prefixes)
        {
            if (prefixes == null || string.IsNullOrEmpty(name)) return false;
            for (int i = 0; i < prefixes.Length; ++i)
            {
                string p = prefixes[i];
                if (string.IsNullOrEmpty(p)) continue;
                if (name.StartsWith(p, StringComparison.Ordinal))
                    return true;
                // Match bare namespace alias `local ED = CS.UnityEditor` against `"UnityEditor."`
                if (p.EndsWith(".", StringComparison.Ordinal) &&
                    p.Length == name.Length + 1 &&
                    string.CompareOrdinal(p, 0, name, 0, name.Length) == 0)
                    return true;
            }
            return false;
        }

        /// <summary>Tokenize Lua 5.3 source while accurately handling comments, escapes (\z), and long brackets.</summary>
        static List<Token> TokenizeLua(string text)
        {
            var tokens = new List<Token>(Math.Max(64, text.Length / 8));
            int n = text.Length;
            int i = 0;
            int line = 1;
            if (n > 0 && text[0] == '\uFEFF') ++i; // UTF-8 BOM

            while (i < n)
            {
                char c = text[i];
                if (c == '\n') { ++line; ++i; continue; }
                if (char.IsWhiteSpace(c)) { ++i; continue; }

                // Comments: --[[ ... ]] or -- ...
                if (c == '-' && i + 1 < n && text[i + 1] == '-')
                {
                    i += 2;
                    int eq = TryLongBracketOpen(text, i);
                    if (eq >= 0)
                    {
                        i += eq + 2;
                        i = SkipLongBracketBody(text, i, eq, ref line, out _);
                    }
                    else
                    {
                        while (i < n && text[i] != '\n') ++i;
                    }
                    continue;
                }

                // Long bracket string: [[ ... ]] or [=[ ... ]=] (Lua 5.3 §3.1 strips immediate first newline)
                if (c == '[')
                {
                    int eq = TryLongBracketOpen(text, i);
                    if (eq >= 0)
                    {
                        int startLine = line;
                        i += eq + 2;
                        if (i < n && text[i] == '\r') { ++i; if (i < n && text[i] == '\n') { ++i; ++line; } }
                        else if (i < n && text[i] == '\n') { ++i; ++line; }
                        int bodyStart = i;
                        int next = SkipLongBracketBody(text, i, eq, ref line, out int bodyEnd);
                        int bodyLen = Math.Max(0, bodyEnd - bodyStart);
                        tokens.Add(new Token(TokKind.String, text.Substring(bodyStart, bodyLen), startLine));
                        i = next;
                        continue;
                    }
                    tokens.Add(new Token(TokKind.LBracket, "[", line));
                    ++i;
                    continue;
                }

                if (c == ']') { tokens.Add(new Token(TokKind.RBracket, "]", line)); ++i; continue; }
                if (c == '{') { tokens.Add(new Token(TokKind.LBrace, "{", line)); ++i; continue; }
                if (c == '}') { tokens.Add(new Token(TokKind.RBrace, "}", line)); ++i; continue; }
                if (c == '(') { tokens.Add(new Token(TokKind.LParen, "(", line)); ++i; continue; }
                if (c == ')') { tokens.Add(new Token(TokKind.RParen, ")", line)); ++i; continue; }
                if (c == ',') { tokens.Add(new Token(TokKind.Comma, ",", line)); ++i; continue; }
                if (c == ';') { tokens.Add(new Token(TokKind.Semi, ";", line)); ++i; continue; }
                if (c == '.')
                {
                    if (i + 1 < n && text[i + 1] == '.')
                    {
                        if (i + 2 < n && text[i + 2] == '.')
                        {
                            tokens.Add(new Token(TokKind.Other, "...", line));
                            i += 3;
                        }
                        else
                        {
                            tokens.Add(new Token(TokKind.Op, "..", line));
                            i += 2;
                        }
                    }
                    else
                    {
                        tokens.Add(new Token(TokKind.Dot, ".", line));
                        ++i;
                    }
                    continue;
                }
                if (c == ':')
                {
                    if (i + 1 < n && text[i + 1] == ':') { i += 2; tokens.Add(new Token(TokKind.DoubleColon, "::", line)); }
                    else { tokens.Add(new Token(TokKind.Colon, ":", line)); ++i; }
                    continue;
                }
                if (c == '=')
                {
                    if (i + 1 < n && text[i + 1] == '=') { i += 2; tokens.Add(new Token(TokKind.Op, "==", line)); }
                    else { tokens.Add(new Token(TokKind.Equals, "=", line)); ++i; }
                    continue;
                }
                if (c == '~' || c == '<' || c == '>' || c == '/')
                {
                    if (i + 1 < n && (text[i + 1] == '=' || (c == '<' && text[i + 1] == '<') || (c == '>' && text[i + 1] == '>') || (c == '/' && text[i + 1] == '/')))
                    {
                        tokens.Add(new Token(TokKind.Op, text.Substring(i, 2), line));
                        i += 2;
                    }
                    else
                    {
                        tokens.Add(new Token(TokKind.Op, c.ToString(), line));
                        ++i;
                    }
                    continue;
                }
                if (c == '+' || c == '-' || c == '*' || c == '%' || c == '^' || c == '#' || c == '&' || c == '|')
                {
                    tokens.Add(new Token(TokKind.Op, c.ToString(), line));
                    ++i;
                    continue;
                }

                // Quoted string literal: '...' or "..."
                if (c == '"' || c == '\'')
                {
                    char quote = c;
                    int startLine = line;
                    ++i;
                    var sb = new StringBuilder();
                    while (i < n && text[i] != quote)
                    {
                        if (text[i] == '\\' && i + 1 < n)
                        {
                            char esc = text[i + 1];
                            if (esc == 'z')
                            {
                                // Lua 5.3 \z skips any following span of whitespace characters.
                                i += 2;
                                while (i < n && char.IsWhiteSpace(text[i]))
                                {
                                    if (text[i] == '\n') ++line;
                                    ++i;
                                }
                            }
                            else if (esc == '\r')
                            {
                                sb.Append('\n');
                                i += (i + 2 < n && text[i + 2] == '\n') ? 3 : 2;
                                ++line;
                            }
                            else if (esc == '\n')
                            {
                                sb.Append('\n');
                                ++line;
                                i += 2;
                            }
                            else
                            {
                                switch (esc)
                                {
                                    case 'n': sb.Append('\n'); break;
                                    case 'r': sb.Append('\r'); break;
                                    case 't': sb.Append('\t'); break;
                                    case '\\': sb.Append('\\'); break;
                                    case '"': sb.Append('"'); break;
                                    case '\'': sb.Append('\''); break;
                                    default: sb.Append(esc); break;
                                }
                                i += 2;
                            }
                        }
                        else
                        {
                            if (text[i] == '\n') ++line;
                            sb.Append(text[i]);
                            ++i;
                        }
                    }
                    if (i < n) ++i;
                    tokens.Add(new Token(TokKind.String, sb.ToString(), startLine));
                    continue;
                }

                // Identifier or keyword
                if (IsIdentStart(c))
                {
                    int start = i;
                    ++i;
                    while (i < n && IsIdentPart(text[i])) ++i;
                    string ident = text.Substring(start, i - start);
                    tokens.Add(new Token(ClassifyWord(ident), ident, line));
                    continue;
                }

                // Numbers (never swallow Lua '..' concat operator)
                if (char.IsDigit(c))
                {
                    ++i;
                    while (i < n && (char.IsLetterOrDigit(text[i]) || text[i] == '_' ||
                           (text[i] == '.' && !(i + 1 < n && text[i + 1] == '.')))) ++i;
                    tokens.Add(new Token(TokKind.Number, "0", line));
                    continue;
                }

                tokens.Add(new Token(TokKind.Other, c.ToString(), line));
                ++i;
            }
            return tokens;
        }

        static TokKind ClassifyWord(string w)
        {
            switch (w)
            {
                case "local": return TokKind.KeywordLocal;
                case "function": return TokKind.KeywordFunction;
                case "do": return TokKind.KeywordDo;
                case "then": return TokKind.KeywordThen;
                case "repeat": return TokKind.KeywordRepeat;
                case "end": return TokKind.KeywordEnd;
                case "until": return TokKind.KeywordUntil;
                case "else": return TokKind.KeywordElse;
                case "elseif": return TokKind.KeywordElseIf;
                case "for": return TokKind.KeywordFor;
                case "in": return TokKind.KeywordIn;
                case "goto": return TokKind.KeywordGoto;
                case "if": return TokKind.KeywordIf;
                case "while": return TokKind.KeywordWhile;
                case "return": return TokKind.KeywordReturn;
                case "break": return TokKind.KeywordBreak;
                case "and": return TokKind.KeywordAnd;
                case "or": return TokKind.KeywordOr;
                case "not": return TokKind.KeywordNot;
                default: return TokKind.Ident;
            }
        }

        static bool IsIdentStart(char c) => (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
        static bool IsIdentPart(char c) => IsIdentStart(c) || (c >= '0' && c <= '9');

        static int TryLongBracketOpen(string text, int pos)
        {
            int n = text.Length;
            if (pos >= n || text[pos] != '[') return -1;
            int i = pos + 1;
            int eq = 0;
            while (i < n && text[i] == '=') { ++eq; ++i; }
            return (i < n && text[i] == '[') ? eq : -1;
        }

        static int SkipLongBracketBody(string text, int pos, int eq, ref int line, out int bodyEnd)
        {
            int n = text.Length;
            int i = pos;
            while (i < n)
            {
                if (text[i] == '\n') { ++line; ++i; continue; }
                if (text[i] == ']')
                {
                    int j = i + 1;
                    int count = 0;
                    while (j < n && text[j] == '=') { ++count; ++j; }
                    if (count == eq && j < n && text[j] == ']')
                    {
                        bodyEnd = i;
                        return j + 1;
                    }
                }
                ++i;
            }
            bodyEnd = n;
            return n;
        }

        static bool IsBinaryOrCallContinuation(TokKind kind)
        {
            switch (kind)
            {
                case TokKind.LParen:
                case TokKind.String:
                case TokKind.LBrace:
                case TokKind.LBracket:
                case TokKind.Colon:
                case TokKind.Op:
                case TokKind.KeywordAnd:
                case TokKind.KeywordOr:
                    return true;
                default:
                    return false;
            }
        }

        static bool IsExpressionBoundary(TokKind kind)
        {
            switch (kind)
            {
                case TokKind.Comma:
                case TokKind.Semi:
                case TokKind.RParen:
                case TokKind.RBracket:
                case TokKind.RBrace:
                case TokKind.KeywordLocal:
                case TokKind.KeywordDo:
                case TokKind.KeywordThen:
                case TokKind.KeywordRepeat:
                case TokKind.KeywordEnd:
                case TokKind.KeywordUntil:
                case TokKind.KeywordElse:
                case TokKind.KeywordElseIf:
                case TokKind.KeywordFor:
                case TokKind.KeywordIn:
                case TokKind.KeywordGoto:
                case TokKind.KeywordIf:
                case TokKind.KeywordWhile:
                case TokKind.KeywordReturn:
                case TokKind.KeywordBreak:
                    return true;
                default:
                    return false;
            }
        }

        static bool IsPrefixExprStarter(TokKind kind) =>
            kind == TokKind.Ident || kind == TokKind.LParen;

        static bool IsExpressionContinuation(TokKind prev, TokKind next)
        {
            if (prev == TokKind.Op || prev == TokKind.KeywordAnd || prev == TokKind.KeywordOr ||
                prev == TokKind.KeywordNot || prev == TokKind.Dot || prev == TokKind.Colon ||
                prev == TokKind.Equals)
                return true;
            if (next == TokKind.Op || next == TokKind.KeywordAnd || next == TokKind.KeywordOr ||
                next == TokKind.Dot || next == TokKind.Colon || next == TokKind.LParen ||
                next == TokKind.LBracket || next == TokKind.LBrace || next == TokKind.String)
                return true;
            return false;
        }

        /// <summary>
        /// Extract CS.* chains from Lua with structured Block/Table container stack,
        /// Lua 5.3 §3.5 evaluate-RHS-before-commit-LHS local/multi-var assignment semantics,
        /// deferred for-var and repeat..until scoping, _G/_ENV.CS, nested '+', and
        /// balanced-bracket closed generics in CS["..."].
        /// </summary>
        public static List<(string[] chain, int line)> ExtractChainsFromLua(string luaSource)
        {
            var results = new List<(string[] chain, int line)>();
            var tokens = TokenizeLua(luaSource);
            // Scope stack: index 0 = file scope. null entry = shadowed non-CS local/parameter tombstone.
            var scopes = new List<Dictionary<string, string[]>> { new Dictionary<string, string[]>(StringComparer.Ordinal) };
            var scopeKinds = new List<ScopeKind> { ScopeKind.Root };
            var containers = new List<ContainerKind> { ContainerKind.Block };
            var pendingForLocals = new List<string>();
            int count = tokens.Count;
            int i = 0;

            bool InTableConstructor() => containers.Count > 0 && containers[containers.Count - 1] == ContainerKind.Table;
            void PushBlockScope(ScopeKind kind = ScopeKind.Block)
            {
                containers.Add(ContainerKind.Block);
                scopes.Add(new Dictionary<string, string[]>(StringComparer.Ordinal));
                scopeKinds.Add(kind);
            }
            void PopBlockScope()
            {
                if (containers.Count > 1 && containers[containers.Count - 1] == ContainerKind.Block)
                    containers.RemoveAt(containers.Count - 1);
                if (scopes.Count > 1)
                    scopes.RemoveAt(scopes.Count - 1);
                if (scopeKinds.Count > 1)
                    scopeKinds.RemoveAt(scopeKinds.Count - 1);
            }
            void BindScope(string name, string[] chain, bool isLocal)
            {
                if (isLocal)
                {
                    scopes[scopes.Count - 1][name] = chain;
                    return;
                }
                // Static-analysis soundness: assignments inside a deferred function body must NEVER
                // clobber outer captured CS.* aliases (e.g. `Reset = function() UG = nil end`), and
                // clearing an alias (`chain == null`) inside a conditional/loop block must stay local
                // to that branch so subsequent outer code never drops a live CS.* reference.
                int funcBoundary = 0;
                for (int s = scopeKinds.Count - 1; s >= 0; --s)
                {
                    if (scopeKinds[s] == ScopeKind.Function)
                    {
                        funcBoundary = s;
                        break;
                    }
                }
                for (int s = scopes.Count - 1; s >= funcBoundary; --s)
                {
                    if (scopes[s].ContainsKey(name))
                    {
                        if (chain == null && s < scopes.Count - 1)
                            scopes[scopes.Count - 1][name] = null;
                        else
                            scopes[s][name] = chain;
                        return;
                    }
                }
                if (funcBoundary > 0)
                {
                    scopes[funcBoundary][name] = chain;
                    return;
                }
                if (chain == null && scopes.Count > 1)
                    scopes[scopes.Count - 1][name] = null;
                else
                    scopes[0][name] = chain;
            }

            // Scan a single sub-expression span [start, end) for any CS.* references (including
            // nested function bodies / table constructors) using current scopes without leaking
            // temporary container state.
            void ScanExpressionSpan(int start, int end)
            {
                int savedScopes = scopes.Count;
                int savedScopeKinds = scopeKinds.Count;
                int savedContainers = containers.Count;
                int p = start;
                while (p < end)
                {
                    p = ProcessToken(p, end);
                }
                while (scopes.Count > savedScopes) scopes.RemoveAt(scopes.Count - 1);
                while (scopeKinds.Count > savedScopeKinds) scopeKinds.RemoveAt(scopeKinds.Count - 1);
                while (containers.Count > savedContainers) containers.RemoveAt(containers.Count - 1);
            }

            // Find the end of one Lua expression starting at pos (bounded by limit) at delimiter/block depth 0.
            int FindExpressionEnd(int pos, int limit)
            {
                int p = pos;
                int paren = 0, bracket = 0, brace = 0, funcDepth = 0;
                while (p < limit)
                {
                    var k = tokens[p].Kind;
                    if (paren == 0 && bracket == 0 && brace == 0 && funcDepth == 0)
                    {
                        if (k == TokKind.Comma || k == TokKind.Semi) break;
                        if (p > pos && IsExpressionBoundary(k)) break;
                        if (k == TokKind.DoubleColon) break;
                        // Two adjacent non-continuing tokens signal the start of the next statement
                        // (e.g. `local a = CS.Foo` followed on next line by `local b = ...` or `a.Bar()`).
                        if (p > pos && !IsExpressionContinuation(tokens[p - 1].Kind, k))
                            break;
                    }

                    if (k == TokKind.LParen) ++paren;
                    else if (k == TokKind.RParen) { if (paren > 0) --paren; else break; }
                    else if (k == TokKind.LBracket) ++bracket;
                    else if (k == TokKind.RBracket) { if (bracket > 0) --bracket; else break; }
                    else if (k == TokKind.LBrace) ++brace;
                    else if (k == TokKind.RBrace) { if (brace > 0) --brace; else break; }
                    else if (k == TokKind.KeywordFunction || k == TokKind.KeywordDo || k == TokKind.KeywordThen || k == TokKind.KeywordRepeat)
                        ++funcDepth;
                    else if (k == TokKind.KeywordElseIf && funcDepth > 0)
                        --funcDepth;
                    else if (k == TokKind.KeywordEnd || k == TokKind.KeywordUntil)
                    {
                        if (funcDepth > 0) --funcDepth;
                        else break;
                    }
                    ++p;
                }
                return p;
            }

            // Evaluate a comma-separated RHS list starting at rhsStart against the CURRENT (pre-commit) scopes,
            // extracting all CS.* chains inside every RHS expression and returning aliasable chains per slot.
            int EvaluateRhsList(int rhsStart, int limit, List<string[]> outBindings)
            {
                int p = rhsStart;
                while (p < limit)
                {
                    int exprEnd = FindExpressionEnd(p, limit);
                    if (exprEnd <= p) break;

                    string[] aliasChain = null;
                    if (TryStartRoot(tokens, p, scopes, out var rootPrefix, out int afterRoot, out int line))
                    {
                        int next = ReadChain(tokens, afterRoot, rootPrefix, line, results, out var chain, out bool endedWithColon);
                        bool pureAlias = next == exprEnd && !endedWithColon &&
                            (next >= limit || !IsBinaryOrCallContinuation(tokens[next].Kind));
                        if (pureAlias)
                        {
                            if (chain.Length > 0)
                                results.Add((chain, line));
                            aliasChain = chain; // Empty array for `local cs = CS`, non-empty for `local UE = CS.UnityEngine`
                        }
                        else
                        {
                            // Complex expression (call, call-sugar, indexing, binary op): scan full span cleanly.
                            ScanExpressionSpan(p, exprEnd);
                            aliasChain = null;
                        }
                    }
                    else
                    {
                        ScanExpressionSpan(p, exprEnd);
                        aliasChain = null;
                    }

                    outBindings.Add(aliasChain);
                    p = exprEnd;
                    if (p < limit && tokens[p].Kind == TokKind.Comma)
                    {
                        ++p;
                        continue;
                    }
                    break;
                }
                return p;
            }

            // Detect non-local assignment `lhs1, lhs2, ... = rhs1, rhs2, ...` starting at pos.
            // Each lhs entry is either a simple identifier name (bindable) or null (member/index write).
            bool TryParseNonLocalLhsList(int start, int limit, out List<string> lhsIdents, out int equalsPos)
            {
                lhsIdents = null;
                equalsPos = -1;
                int p = start;
                var list = new List<string>();
                while (p < limit)
                {
                    if (tokens[p].Kind != TokKind.Ident) return false;
                    string baseIdent = tokens[p].Text;
                    ++p;
                    bool isSimple = true;
                    // Consume any trailing `.field` or `[expr]` selectors on this lvalue.
                    while (p < limit)
                    {
                        if (tokens[p].Kind == TokKind.Dot && p + 1 < limit && tokens[p + 1].Kind == TokKind.Ident)
                        {
                            isSimple = false;
                            p += 2;
                            continue;
                        }
                        if (tokens[p].Kind == TokKind.LBracket)
                        {
                            isSimple = false;
                            int depth = 1;
                            ++p;
                            while (p < limit && depth > 0)
                            {
                                if (tokens[p].Kind == TokKind.LBracket) ++depth;
                                else if (tokens[p].Kind == TokKind.RBracket) --depth;
                                ++p;
                            }
                            continue;
                        }
                        break;
                    }
                    list.Add(isSimple ? baseIdent : null);
                    if (p < limit && tokens[p].Kind == TokKind.Comma)
                    {
                        ++p;
                        continue;
                    }
                    if (p < limit && tokens[p].Kind == TokKind.Equals)
                    {
                        lhsIdents = list;
                        equalsPos = p;
                        return true;
                    }
                    return false;
                }
                return false;
            }

            int ProcessToken(int idx, int limit)
            {
                var tok = tokens[idx];

                // Track table constructors as nested containers so `{ fn = function() local UE = CS.X end }`
                // keeps `inTable == false` inside the nested function block!
                if (tok.Kind == TokKind.LBrace)
                {
                    containers.Add(ContainerKind.Table);
                    return idx + 1;
                }
                if (tok.Kind == TokKind.RBrace)
                {
                    if (containers.Count > 1 && containers[containers.Count - 1] == ContainerKind.Table)
                        containers.RemoveAt(containers.Count - 1);
                    return idx + 1;
                }

                // Function scope (including implicit `self` for `function M:Foo(...)`).
                if (tok.Kind == TokKind.KeywordFunction)
                {
                    PushBlockScope(ScopeKind.Function);
                    int p = idx + 1;
                    bool hasColon = false;
                    while (p < limit && (tokens[p].Kind == TokKind.Ident || tokens[p].Kind == TokKind.Dot || tokens[p].Kind == TokKind.Colon))
                    {
                        if (tokens[p].Kind == TokKind.Colon) hasColon = true;
                        ++p;
                    }
                    if (hasColon)
                        scopes[scopes.Count - 1]["self"] = null;
                    if (p < limit && tokens[p].Kind == TokKind.LParen)
                    {
                        ++p;
                        while (p < limit && tokens[p].Kind != TokKind.RParen)
                        {
                            if (tokens[p].Kind == TokKind.Ident)
                                scopes[scopes.Count - 1][tokens[p].Text] = null;
                            ++p;
                        }
                        if (p < limit && tokens[p].Kind == TokKind.RParen) ++p;
                    }
                    return p;
                }

                // `for` induction variables belong ONLY to the upcoming `do ... end` scope, never the outer scope.
                if (tok.Kind == TokKind.KeywordFor)
                {
                    pendingForLocals.Clear();
                    int p = idx + 1;
                    while (p < limit && tokens[p].Kind != TokKind.Equals &&
                           tokens[p].Kind != TokKind.KeywordIn && tokens[p].Kind != TokKind.KeywordDo)
                    {
                        if (tokens[p].Kind == TokKind.Ident)
                            pendingForLocals.Add(tokens[p].Text);
                        ++p;
                    }
                    return p;
                }

                if (tok.Kind == TokKind.KeywordDo || tok.Kind == TokKind.KeywordThen || tok.Kind == TokKind.KeywordRepeat)
                {
                    PushBlockScope();
                    if (tok.Kind == TokKind.KeywordDo && pendingForLocals.Count > 0)
                    {
                        for (int k = 0; k < pendingForLocals.Count; ++k)
                            scopes[scopes.Count - 1][pendingForLocals[k]] = null;
                        pendingForLocals.Clear();
                    }
                    return idx + 1;
                }

                if (tok.Kind == TokKind.KeywordElse)
                {
                    PopBlockScope();
                    PushBlockScope();
                    return idx + 1;
                }

                if (tok.Kind == TokKind.KeywordElseIf)
                {
                    PopBlockScope();
                    return idx + 1;
                }

                if (tok.Kind == TokKind.KeywordEnd)
                {
                    PopBlockScope();
                    return idx + 1;
                }

                // Lua 5.3 §3.5: locals declared inside `repeat ... until cond` remain in scope during `cond`!
                if (tok.Kind == TokKind.KeywordUntil)
                {
                    int condEnd = FindExpressionEnd(idx + 1, limit);
                    if (condEnd > idx + 1)
                        ScanExpressionSpan(idx + 1, condEnd);
                    PopBlockScope();
                    return condEnd;
                }

                // `local function foo(...)`: shadow `foo` in enclosing scope, then let KeywordFunction handle body.
                if (tok.Kind == TokKind.KeywordLocal && idx + 1 < limit && tokens[idx + 1].Kind == TokKind.KeywordFunction)
                {
                    if (idx + 2 < limit && tokens[idx + 2].Kind == TokKind.Ident)
                        scopes[scopes.Count - 1][tokens[idx + 2].Text] = null;
                    return idx + 1;
                }

                // Local declaration: `local a, b, ... [= rhs1, rhs2, ...]`
                // Always allowed in any block (even inside a function defined inside a table constructor).
                // Evaluate ALL RHS expressions against PRE-DECLARATION scopes BEFORE committing LHS names!
                if (tok.Kind == TokKind.KeywordLocal)
                {
                    int p = idx + 1;
                    var lhsNames = new List<string>();
                    while (p < limit && tokens[p].Kind == TokKind.Ident)
                    {
                        lhsNames.Add(tokens[p].Text);
                        ++p;
                        if (p < limit && tokens[p].Kind == TokKind.Comma) ++p;
                        else break;
                    }
                    var rhsBindings = new List<string[]>();
                    if (p < limit && tokens[p].Kind == TokKind.Equals)
                        p = EvaluateRhsList(p + 1, limit, rhsBindings);
                    for (int k = 0; k < lhsNames.Count; ++k)
                    {
                        string[] binding = (k < rhsBindings.Count) ? rhsBindings[k] : null;
                        BindScope(lhsNames[k], binding, isLocal: true);
                    }
                    return p;
                }

                bool precededByMemberOrLabel = idx > 0 && (
                    tokens[idx - 1].Kind == TokKind.Dot ||
                    tokens[idx - 1].Kind == TokKind.Colon ||
                    tokens[idx - 1].Kind == TokKind.DoubleColon ||
                    tokens[idx - 1].Kind == TokKind.KeywordGoto);

                // Non-local assignment (single or multi-variable): `a, b = CS.UnityEngine, CS.System`
                if (!InTableConstructor() && !precededByMemberOrLabel && tok.Kind == TokKind.Ident &&
                    TryParseNonLocalLhsList(idx, limit, out var nlLhs, out int eqPos))
                {
                    // Scan any CS.* chains that appear inside complex lvalues (e.g. `CS.MyCfg.Val = 1`).
                    int lscan = idx;
                    while (lscan < eqPos)
                    {
                        if (!(lscan > idx && (tokens[lscan - 1].Kind == TokKind.Dot || tokens[lscan - 1].Kind == TokKind.Colon)) &&
                            TryStartRoot(tokens, lscan, scopes, out var lprefix, out int lafter, out int lline))
                        {
                            int lnext = ReadChain(tokens, lafter, lprefix, lline, results, out var lchain, out _);
                            if (lchain.Length > 0) results.Add((lchain, lline));
                            lscan = lnext;
                            continue;
                        }
                        ++lscan;
                    }

                    var rhsBindings = new List<string[]>();
                    int nextPos = EvaluateRhsList(eqPos + 1, limit, rhsBindings);
                    for (int k = 0; k < nlLhs.Count; ++k)
                    {
                        string lhsName = nlLhs[k];
                        if (lhsName == null) continue; // Member/index write (`t.k = ...`) does not bind a variable
                        string[] binding = (k < rhsBindings.Count) ? rhsBindings[k] : null;
                        if (binding != null || ResolveScopedAlias(lhsName, scopes, out _))
                            BindScope(lhsName, binding, isLocal: false);
                    }
                    return nextPos;
                }

                // Standalone CS.*, _G.CS.*, or aliased expression (skip after '.', ':', '::', or 'goto').
                if (!precededByMemberOrLabel &&
                    TryStartRoot(tokens, idx, scopes, out var prefix, out int after, out int chainLine))
                {
                    int next = ReadChain(tokens, after, prefix, chainLine, results, out var chain, out _);
                    if (chain.Length > 0)
                        results.Add((chain, chainLine));
                    return next;
                }

                return idx + 1;
            }

            while (i < count)
            {
                i = ProcessToken(i, count);
            }
            return results;
        }

        static bool TryLookupLexicalBinding(string ident, List<Dictionary<string, string[]>> scopes, out string[] prefix)
        {
            for (int s = scopes.Count - 1; s >= 0; --s)
            {
                if (scopes[s].TryGetValue(ident, out var found))
                {
                    prefix = found; // null indicates an explicit non-CS local/parameter tombstone
                    return true;
                }
            }
            prefix = null;
            return false;
        }

        static bool ResolveScopedAlias(string ident, List<Dictionary<string, string[]>> scopes, out string[] prefix)
        {
            if (TryLookupLexicalBinding(ident, scopes, out var found) && found != null)
            {
                prefix = found;
                return true;
            }
            prefix = null;
            return false;
        }

        static bool TryStartRoot(List<Token> tokens, int pos, List<Dictionary<string, string[]>> scopes,
            out string[] prefix, out int nextPos, out int line)
        {
            prefix = null;
            nextPos = pos;
            line = 0;
            int count = tokens.Count;
            if (pos >= count || tokens[pos].Kind != TokKind.Ident) return false;

            string name = tokens[pos].Text;
            line = tokens[pos].Line;

            // Always resolve lexical scope bindings FIRST (including shadowed `CS`, `_G`, and `_ENV`).
            if (TryLookupLexicalBinding(name, scopes, out var bound))
            {
                if (bound == null) return false;
                prefix = bound;
                nextPos = pos + 1;
                return true;
            }

            if (name == "CS")
            {
                prefix = Array.Empty<string>();
                nextPos = pos + 1;
                return true;
            }

            // Support unshadowed global `_G.CS`, `_ENV.CS`, `_G["CS"]`, `_ENV["CS"]`
            if (name == "_G" || name == "_ENV")
            {
                if (pos + 2 < count && tokens[pos + 1].Kind == TokKind.Dot &&
                    tokens[pos + 2].Kind == TokKind.Ident && tokens[pos + 2].Text == "CS")
                {
                    prefix = Array.Empty<string>();
                    nextPos = pos + 3;
                    return true;
                }
                if (pos + 3 < count && tokens[pos + 1].Kind == TokKind.LBracket &&
                    tokens[pos + 2].Kind == TokKind.String && tokens[pos + 2].Text == "CS" &&
                    tokens[pos + 3].Kind == TokKind.RBracket)
                {
                    prefix = Array.Empty<string>();
                    nextPos = pos + 4;
                    return true;
                }
                return false;
            }

            return false;
        }

        // Parse closed-generic, multi-dimensional array, nested-type, and assembly-qualified CLR strings inside CS["..."], e.g.
        //   "System.Collections.Generic.List`1[System.Int32], mscorlib"
        //   "System.Collections.Generic.Dictionary`2[[System.String, mscorlib],[MyNs.Item, Assembly-CSharp]], mscorlib"
        //   "MyNs.Outer`1[MyNs.Arg]+Inner"
        //   "MyNs.Item[,], Assembly-CSharp"
        static void AppendBracketSegments(string raw, List<string> mainSegs, int line, List<(string[] chain, int line)> extraResults)
        {
            if (string.IsNullOrWhiteSpace(raw)) return;
            string typeSpec = StripTopLevelAssemblyQualification(raw.Trim());
            if (string.IsNullOrEmpty(typeSpec)) return;

            int openBracket = typeSpec.IndexOf('[');
            if (openBracket > 0)
            {
                int closeBracket = FindMatchingBracket(typeSpec, openBracket);
                if (closeBracket > openBracket)
                {
                    string outerType = typeSpec.Substring(0, openBracket).Trim();
                    string inside = typeSpec.Substring(openBracket + 1, closeBracket - openBracket - 1);
                    string suffix = typeSpec.Substring(closeBracket + 1).Trim();

                    AddDottedAndNested(outerType, mainSegs);

                    // Distinguish array rank specifiers (`[]`, `[,]`, `[*]`) from generic argument lists.
                    if (!IsArrayRankSpecifier(inside))
                    {
                        foreach (var arg in SplitGenericArguments(inside))
                        {
                            var argSegs = new List<string>();
                            AppendBracketSegments(arg, argSegs, line, extraResults);
                            if (argSegs.Count > 0)
                                extraResults.Add((argSegs.ToArray(), line));
                        }
                    }

                    // Preserve any trailing `+Nested` or further bracket qualifiers after `]`.
                    if (!string.IsNullOrEmpty(suffix))
                    {
                        if (suffix[0] == '+') suffix = suffix.Substring(1);
                        if (!string.IsNullOrEmpty(suffix) && !IsAllArraySuffixes(suffix))
                            AppendBracketSegments(suffix, mainSegs, line, extraResults);
                    }
                    return;
                }
            }

            AddDottedAndNested(typeSpec, mainSegs);
        }

        static string StripTopLevelAssemblyQualification(string typeSpec)
        {
            int depth = 0;
            for (int i = 0; i < typeSpec.Length; ++i)
            {
                char c = typeSpec[i];
                if (c == '[') ++depth;
                else if (c == ']' && depth > 0) --depth;
                else if (c == ',' && depth == 0)
                    return typeSpec.Substring(0, i).Trim();
            }
            return typeSpec.Trim();
        }

        static int FindMatchingBracket(string s, int openPos)
        {
            int depth = 0;
            for (int i = openPos; i < s.Length; ++i)
            {
                if (s[i] == '[') ++depth;
                else if (s[i] == ']')
                {
                    --depth;
                    if (depth == 0) return i;
                }
            }
            return -1;
        }

        static bool IsArrayRankSpecifier(string inside)
        {
            for (int i = 0; i < inside.Length; ++i)
            {
                char c = inside[i];
                if (c != ',' && c != '*' && !char.IsWhiteSpace(c)) return false;
            }
            return true;
        }

        static bool IsAllArraySuffixes(string suffix)
        {
            for (int i = 0; i < suffix.Length; ++i)
            {
                char c = suffix[i];
                if (c != '[' && c != ']' && c != ',' && c != '*' && !char.IsWhiteSpace(c)) return false;
            }
            return true;
        }

        static void AddDottedAndNested(string typeName, List<string> segs)
        {
            if (string.IsNullOrWhiteSpace(typeName)) return;
            foreach (var part in typeName.Replace('+', '.').Split('.'))
            {
                string p = part.Trim();
                if (!string.IsNullOrEmpty(p)) segs.Add(p);
            }
        }

        static List<string> SplitGenericArguments(string body)
        {
            var args = new List<string>();
            int depth = 0;
            int start = 0;
            for (int i = 0; i < body.Length; ++i)
            {
                char c = body[i];
                if (c == '[') ++depth;
                else if (c == ']' && depth > 0) --depth;
                else if (c == ',' && depth == 0)
                {
                    AddTrimmedArg(body.Substring(start, i - start), args);
                    start = i + 1;
                }
            }
            if (start < body.Length)
                AddTrimmedArg(body.Substring(start), args);
            return args;
        }

        static void AddTrimmedArg(string raw, List<string> args)
        {
            string s = raw.Trim();
            while (s.Length >= 2 && s[0] == '[' && FindMatchingBracket(s, 0) == s.Length - 1)
                s = s.Substring(1, s.Length - 2).Trim();
            if (!string.IsNullOrEmpty(s)) args.Add(s);
        }

        static int ReadChain(List<Token> tokens, int pos, string[] prefix, int line,
            List<(string[] chain, int line)> extraResults, out string[] chain, out bool endedWithColon)
        {
            var segs = new List<string>(prefix);
            int count = tokens.Count;
            endedWithColon = false;

            while (pos < count)
            {
                if (tokens[pos].Kind == TokKind.Dot && pos + 1 < count && tokens[pos + 1].Kind == TokKind.Ident)
                {
                    segs.Add(tokens[pos + 1].Text);
                    pos += 2;
                    continue;
                }
                if (tokens[pos].Kind == TokKind.LBracket && pos + 2 < count &&
                    tokens[pos + 1].Kind == TokKind.String && tokens[pos + 2].Kind == TokKind.RBracket)
                {
                    AppendBracketSegments(tokens[pos + 1].Text, segs, line, extraResults);
                    pos += 3;
                    continue;
                }
                if (tokens[pos].Kind == TokKind.Colon)
                    endedWithColon = true;
                break;
            }

            chain = segs.ToArray();
            return pos;
        }

        static bool IsPublicType(Type t)
        {
            if (t == null) return false;
            if (t.IsNested) return t.IsNestedPublic && IsPublicType(t.DeclaringType);
            return t.IsPublic;
        }

        static bool IsObsoleteType(Type t)
        {
            if (t == null) return false;
            try { return t.IsDefined(typeof(ObsoleteAttribute), false); }
            catch { return false; }
        }

        static bool EligibleForLuaCallCSharp(Type t) =>
            t != null && IsPublicType(t) && !IsObsoleteType(t) && !t.IsGenericTypeDefinition &&
            !typeof(Delegate).IsAssignableFrom(t) && !t.Name.Contains("<");

        static bool EligibleForReflectionUse(Type t) =>
            t != null && !IsObsoleteType(t) && !t.IsGenericTypeDefinition;

        static void AddEligible(HashSet<string> target, Type t, bool isLuaCall, bool isReflUse)
        {
            if (t == null || string.IsNullOrEmpty(t.FullName)) return;
            if ((isLuaCall && EligibleForLuaCallCSharp(t)) || (isReflUse && EligibleForReflectionUse(t)))
                target.Add(t.FullName);
        }

        /// <summary>
        /// Pure-reflection discovery of [LuaCallCSharp] and [ReflectionUse] types mirroring
        /// Generator.GetGenConfig() exact filters (static config classes only, public/non-obsolete/
        /// non-delegate/non-open-generic rules). Never touches Generator or LuaEnv (zero DLL locking).
        /// </summary>
        static HashSet<string> CollectConfiguredFullNames()
        {
            var configured = new HashSet<string>(StringComparer.Ordinal);
            var luaCallAttr = typeof(XLua.LuaCallCSharpAttribute);
            var reflUseAttr = typeof(XLua.ReflectionUseAttribute);
            const BindingFlags staticFlags = BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;

            foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
            {
                if (asm.IsDynamic) continue;
                Type[] types;
                try { types = asm.GetTypes(); }
                catch (ReflectionTypeLoadException rtle) { types = rtle.Types; }
                catch { continue; }
                if (types == null) continue;

                for (int i = 0; i < types.Length; ++i)
                {
                    var t = types[i];
                    if (t == null) continue;

                    try
                    {
                        bool hasLcc = t.IsDefined(luaCallAttr, false);
                        bool hasRefl = t.IsDefined(reflUseAttr, false);
                        if (hasLcc || hasRefl)
                            AddEligible(configured, t, hasLcc, hasRefl);
                    }
                    catch { }

                    // Mirror Generator.cs:1490 strictly: only static classes hold static config lists.
                    if (!t.IsAbstract || !t.IsSealed || t.IsGenericTypeDefinition) continue;

                    FieldInfo[] fields;
                    try { fields = t.GetFields(staticFlags); }
                    catch { fields = Array.Empty<FieldInfo>(); }
                    for (int fIdx = 0; fIdx < fields.Length; ++fIdx)
                    {
                        var f = fields[fIdx];
                        try
                        {
                            bool hasLcc = f.IsDefined(luaCallAttr, false);
                            bool hasRefl = f.IsDefined(reflUseAttr, false);
                            if (!hasLcc && !hasRefl) continue;
                            if (!typeof(IEnumerable<Type>).IsAssignableFrom(f.FieldType)) continue;
                            if (f.GetValue(null) is IEnumerable<Type> list)
                                foreach (var item in list)
                                    AddEligible(configured, item, hasLcc, hasRefl);
                        }
                        catch (Exception ex)
                        {
                            Debug.LogWarning($"[XZLua] Skipped config field {t.FullName}.{f.Name}: {ex.Message}");
                        }
                    }

                    PropertyInfo[] props;
                    try { props = t.GetProperties(staticFlags); }
                    catch { props = Array.Empty<PropertyInfo>(); }
                    for (int pIdx = 0; pIdx < props.Length; ++pIdx)
                    {
                        var p = props[pIdx];
                        try
                        {
                            bool hasLcc = p.IsDefined(luaCallAttr, false);
                            bool hasRefl = p.IsDefined(reflUseAttr, false);
                            if (!hasLcc && !hasRefl) continue;
                            if (!typeof(IEnumerable<Type>).IsAssignableFrom(p.PropertyType)) continue;
                            var getter = p.GetGetMethod(true);
                            if (getter == null || getter.GetParameters().Length != 0) continue;
                            if (getter.Invoke(null, null) is IEnumerable<Type> list)
                                foreach (var item in list)
                                    AddEligible(configured, item, hasLcc, hasRefl);
                        }
                        catch (Exception ex)
                        {
                            Debug.LogWarning($"[XZLua] Skipped config property {t.FullName}.{p.Name}: {ex.Message}");
                        }
                    }
                }
            }
            return configured;
        }

        static List<string> FindLuaFiles(string projectRoot, string[] roots, string[] extensions)
        {
            var pathComparer = RuntimeInformation.IsOSPlatform(OSPlatform.Windows)
                ? StringComparer.OrdinalIgnoreCase
                : StringComparer.Ordinal;
            var files = new SortedSet<string>(pathComparer);
            string projectNorm = Path.GetFullPath(projectRoot).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string projectPrefix = projectNorm + Path.DirectorySeparatorChar;
            var pathComparison = RuntimeInformation.IsOSPlatform(OSPlatform.Windows)
                ? StringComparison.OrdinalIgnoreCase
                : StringComparison.Ordinal;
            var exts = (extensions ?? new[] { ".lua", ".lua.txt" })
                .Where(e => !string.IsNullOrEmpty(e))
                .Select(e => e.StartsWith(".", StringComparison.Ordinal) ? e : "." + e)
                .ToArray();

            foreach (var relRoot in (roots ?? new[] { "Assets" }))
            {
                if (string.IsNullOrWhiteSpace(relRoot)) continue;
                string rootDir = Path.GetFullPath(Path.Combine(projectNorm, relRoot.Trim()));
                if (!rootDir.StartsWith(projectPrefix, pathComparison) &&
                    !string.Equals(rootDir, projectNorm, pathComparison))
                {
                    Debug.LogWarning("[XZLua] Skipping Lua scan folder outside project root: " + relRoot);
                    continue;
                }
                if (!Directory.Exists(rootDir)) continue;

                var stack = new Stack<string>();
                stack.Push(rootDir);
                while (stack.Count > 0)
                {
                    string dir = stack.Pop();
                    try
                    {
                        if ((File.GetAttributes(dir) & FileAttributes.ReparsePoint) != 0)
                            continue;
                    }
                    catch { continue; }

                    string normDir = dir.Replace('\\', '/');
                    if (normDir.EndsWith("/Editor/Template", StringComparison.OrdinalIgnoreCase) ||
                        normDir.EndsWith("/XZLuaGenerated", StringComparison.OrdinalIgnoreCase))
                        continue;

                    IEnumerable<string> subDirs;
                    try { subDirs = Directory.EnumerateDirectories(dir); }
                    catch { subDirs = Array.Empty<string>(); }
                    foreach (var sub in subDirs)
                    {
                        string folderName = Path.GetFileName(sub);
                        // Skip Unity hidden tilde folders (e.g. Samples~, Plugins~) and dot dirs (.git)
                        if (string.IsNullOrEmpty(folderName) ||
                            folderName.EndsWith("~", StringComparison.Ordinal) ||
                            folderName.StartsWith(".", StringComparison.Ordinal))
                            continue;
                        stack.Push(sub);
                    }

                    IEnumerable<string> dirFiles;
                    try { dirFiles = Directory.EnumerateFiles(dir); }
                    catch { dirFiles = Array.Empty<string>(); }
                    foreach (var file in dirFiles)
                    {
                        try
                        {
                            if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0) continue;
                        }
                        catch { continue; }
                        for (int i = 0; i < exts.Length; ++i)
                        {
                            if (file.EndsWith(exts[i], StringComparison.OrdinalIgnoreCase))
                            {
                                files.Add(file);
                                break;
                            }
                        }
                    }
                }
            }
            return files.ToList();
        }

        public static XZLuaLinkScanReport RunScan(
            XZLuaProjectSettings settings = null,
            bool writeOutputs = true,
            bool allowAssetsMutation = false,
            HashSet<string> targetPlayerAssemblies = null,
            string playerInputDirectory = null)
        {
            var sw = Stopwatch.StartNew();
            if (settings == null)
            {
                var load = XZLuaProjectSettings.LoadWithStatus();
                if (load.IsCorrupted)
                    throw new InvalidOperationException("Corrupted " + XZLuaProjectSettings.RelativePath + " (" + load.FilePath + "): " + load.Error);
                settings = load.Settings;
            }
            var mode = settings.GetLinkScanMode();
            string projectRoot = Path.GetFullPath(Path.Combine(Application.dataPath, ".."));

            var typeIndex = TypeIndex.Build(settings.linkScanExcludePrefixes, targetPlayerAssemblies, playerInputDirectory);
            var configured = CollectConfiguredFullNames();
            var luaFiles = FindLuaFiles(projectRoot, settings.luaSourceRoots, settings.luaFileExtensions);

            var hitsByType = new Dictionary<TypeRecord, (string firstLoc, int count)>();
            var unresolvedMap = new Dictionary<string, string>(StringComparer.Ordinal);
            int totalChains = 0;

            foreach (var file in luaFiles)
            {
                string relFile = file.StartsWith(projectRoot, StringComparison.OrdinalIgnoreCase)
                    ? file.Substring(projectRoot.Length).TrimStart('\\', '/').Replace('\\', '/')
                    : file.Replace('\\', '/');
                string src;
                try { src = File.ReadAllText(file, Encoding.UTF8); }
                catch { continue; }

                var chains = ExtractChainsFromLua(src);
                totalChains += chains.Count;
                for (int c = 0; c < chains.Count; ++c)
                {
                    var (chain, line) = chains[c];
                    if (chain.Length == 0) continue;
                    string loc = relFile + ":" + line;

                    List<TypeRecord> matched = null;
                    for (int len = chain.Length; len >= 1; --len)
                    {
                        string candidate = string.Join(".", chain, 0, len);
                        if (typeIndex.ByDottedName.TryGetValue(candidate, out matched))
                            break;
                    }

                    if (matched != null)
                    {
                        for (int m = 0; m < matched.Count; ++m)
                        {
                            var rec = matched[m];
                            if (hitsByType.TryGetValue(rec, out var prev))
                                hitsByType[rec] = (prev.firstLoc, prev.count + 1);
                            else
                                hitsByType[rec] = (loc, 1);
                        }
                    }
                    else
                    {
                        string fullChain = string.Join(".", chain);
                        if (!IsExcludedPrefix(fullChain, settings.linkScanExcludePrefixes) &&
                            !typeIndex.NamespacePrefixes.Contains(fullChain) &&
                            !typeIndex.IsKnownOtherPlatformChain(chain) &&
                            !unresolvedMap.ContainsKey(fullChain))
                        {
                            unresolvedMap[fullChain] = loc;
                        }
                    }
                }
            }

            var hits = hitsByType
                .OrderBy(kv => kv.Key.AssemblyName, StringComparer.Ordinal)
                .ThenBy(kv => kv.Key.FullName, StringComparer.Ordinal)
                .Select(kv => new XZLuaScanHit
                {
                    assembly = kv.Key.AssemblyName,
                    fullName = kv.Key.FullName,
                    linkFullName = kv.Key.LinkFullName,
                    alreadyConfigured = configured.Contains(kv.Key.FullName),
                    firstLocation = kv.Value.firstLoc,
                    referenceCount = kv.Value.count
                })
                .ToArray();

            var unresolved = unresolvedMap
                .OrderBy(kv => kv.Key, StringComparer.Ordinal)
                .Select(kv => new XZLuaUnresolvedRef { chain = kv.Key, location = kv.Value })
                .ToArray();

            var additional = hits.Where(h => !h.alreadyConfigured).ToArray();
            string xml = RenderLinkXml(additional);
            sw.Stop();

            string libXmlFull = Path.Combine(projectRoot, LibraryXmlRel);
            string libReportFull = Path.Combine(projectRoot, LibraryReportRel);
            string assetsXmlFull = Path.Combine(projectRoot, AssetsXmlRel);

            var report = new XZLuaLinkScanReport
            {
                mode = mode.ToString(),
                scannedFiles = luaFiles.Count,
                totalChains = totalChains,
                resolvedTypes = hits.Length,
                alreadyConfiguredTypes = hits.Length - additional.Length,
                additionalPreservedTypes = additional.Length,
                unresolvedCount = unresolved.Length,
                elapsedMs = Math.Round(sw.Elapsed.TotalMilliseconds, 2),
                xmlPath = LibraryXmlRel,
                hits = hits,
                unresolved = unresolved,
                generatedXml = xml
            };

            if (writeOutputs)
            {
                Directory.CreateDirectory(Path.Combine(projectRoot, LibraryDir));
                var utf8NoBom = new UTF8Encoding(false);
                if (!File.Exists(libXmlFull) || !string.Equals(File.ReadAllText(libXmlFull, Encoding.UTF8), xml, StringComparison.Ordinal))
                    File.WriteAllText(libXmlFull, xml, utf8NoBom);
                File.WriteAllText(libReportFull, (JsonUtility.ToJson(report, true) + "\n").Replace("\r\n", "\n"), utf8NoBom);

                // Never mutate Assets/ mid-build (UnityLinker); only update optional Assets export on manual/UI scan.
                if (allowAssetsMutation)
                {
                    if (mode == XZLuaLinkScanMode.AutoPreserve && settings.linkScanExportToAssets && additional.Length > 0)
                    {
                        Directory.CreateDirectory(Path.GetDirectoryName(assetsXmlFull));
                        string stamped = StampOwnedXml(xml);
                        string existingAssetsXml = File.Exists(assetsXmlFull) ? File.ReadAllText(assetsXmlFull, Encoding.UTF8) : null;
                        if (existingAssetsXml == null || IsOwnedXml(existingAssetsXml))
                        {
                            if (!string.Equals(existingAssetsXml, stamped, StringComparison.Ordinal))
                            {
                                File.WriteAllText(assetsXmlFull, stamped, utf8NoBom);
                                AssetDatabase.ImportAsset(AssetsXmlRel, ImportAssetOptions.ForceSynchronousImport);
                            }
                        }
                    }
                    else
                    {
                        CleanOwnedAssetsXmlIfPresent();
                    }
                }
            }

            return report;
        }

        static string RenderLinkXml(XZLuaScanHit[] additional)
        {
            var sb = new StringBuilder();
            sb.Append("<linker>\n");
            foreach (var grp in additional.GroupBy(h => h.assembly).OrderBy(g => g.Key, StringComparer.Ordinal))
            {
                // Always emit ignoreIfMissing="1" so platform-conditional Lua CS.* references
                // never break cross-platform UnityLinker builds.
                sb.Append("  <assembly fullname=\"")
                  .Append(SecurityElement.Escape(grp.Key))
                  .Append("\" ignoreIfMissing=\"1\">\n");
                foreach (var h in grp.OrderBy(x => x.linkFullName, StringComparer.Ordinal))
                {
                    sb.Append("    <type fullname=\"")
                      .Append(SecurityElement.Escape(h.linkFullName))
                      .Append("\" preserve=\"all\"/>\n");
                }
                sb.Append("  </assembly>\n");
            }
            sb.Append("</linker>\n");
            return sb.ToString();
        }

        static string StampOwnedXml(string body)
        {
            string normalized = body.Replace("\r\n", "\n");
            using (var sha = SHA256.Create())
            {
                string hash = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(normalized))).Replace("-", "");
                return OwnedHeaderPrefix + hash + " -->\n" + normalized;
            }
        }

        static bool IsOwnedXml(string content)
        {
            string normalized = content.Replace("\r\n", "\n");
            int nl = normalized.IndexOf('\n');
            if (nl < 0) return false;
            string first = normalized.Substring(0, nl);
            string body = normalized.Substring(nl + 1);
            return first == StampOwnedXml(body).Split('\n')[0];
        }

        public static void CleanOwnedAssetsXmlIfPresent()
        {
            string projectRoot = Path.GetFullPath(Path.Combine(Application.dataPath, ".."));
            string assetsXmlFull = Path.Combine(projectRoot, AssetsXmlRel);
            if (!File.Exists(assetsXmlFull)) return;
            try
            {
                if (IsOwnedXml(File.ReadAllText(assetsXmlFull, Encoding.UTF8)))
                    AssetDatabase.DeleteAsset(AssetsXmlRel);
            }
            catch { }
        }

        public static string GetLibraryXmlFullPath() =>
            Path.GetFullPath(Path.Combine(Application.dataPath, "..", LibraryXmlRel));

        public static string GetLibraryReportFullPath() =>
            Path.GetFullPath(Path.Combine(Application.dataPath, "..", LibraryReportRel));

        /// <summary>Batch-mode / CI entrypoint: -executeMethod CSObjectWrapEditor.XZLuaLinkScanner.ScanFromCommandLine</summary>
        public static void ScanFromCommandLine()
        {
            var load = XZLuaProjectSettings.LoadWithStatus();
            if (load.IsCorrupted)
                throw new InvalidOperationException("Corrupted " + XZLuaProjectSettings.RelativePath + " (" + load.FilePath + "): " + load.Error);
            var settings = load.Settings;
            string modeOverride = Environment.GetEnvironmentVariable("XZ_LINK_SCAN_MODE");
            if (!string.IsNullOrEmpty(modeOverride))
            {
                if (!XZLuaProjectSettings.TryParseLinkScanMode(modeOverride, out var parsedMode))
                    throw new InvalidOperationException("Invalid XZ_LINK_SCAN_MODE '" + modeOverride + "'. Expected Off, WarnOnly, or AutoPreserve.");
                settings.SetLinkScanMode(parsedMode);
                settings.Save();
            }
            var rep = RunScan(settings, writeOutputs: true, allowAssetsMutation: true);
            Debug.Log($"XZLINKSCAN|mode={rep.mode}|files={rep.scannedFiles}|resolved={rep.resolvedTypes}|additional={rep.additionalPreservedTypes}|unresolved={rep.unresolvedCount}|ms={rep.elapsedMs}");
            if (settings.linkScanFailOnUnresolved && rep.unresolvedCount > 0)
                throw new InvalidOperationException("XZLua link scan found " + rep.unresolvedCount + " unresolved CS.* reference(s).");
        }
    }

    /// <summary>
    /// Feeds auto-discovered Lua CS.* types directly to UnityLinker right before managed stripping,
    /// keeping Assets/ completely untouched during builds while guaranteeing zero stripped types.
    /// </summary>
    internal sealed class XZLuaUnityLinkerProcessor : IUnityLinkerProcessor
    {
        public int callbackOrder => 100;

        public string GenerateAdditionalLinkXmlFile(BuildReport report, UnityLinkerBuildPipelineData data)
        {
            var load = XZLuaProjectSettings.LoadWithStatus();
            if (load.IsCorrupted)
                throw new BuildFailedException("[XZLua] Corrupted settings file " + XZLuaProjectSettings.RelativePath +
                    " (" + load.FilePath + "): " + load.Error + " Fix or restore the file before building.");
            var settings = load.Settings;
            var mode = settings.GetLinkScanMode();
            if (mode == XZLuaLinkScanMode.Off)
                return null;

            HashSet<string> targetAssemblies = null;
            string inputDir = null;
            if (data != null && !string.IsNullOrEmpty(data.inputDirectory) && Directory.Exists(data.inputDirectory))
            {
                inputDir = data.inputDirectory;
                targetAssemblies = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach (var dll in Directory.EnumerateFiles(inputDir, "*.dll", SearchOption.TopDirectoryOnly))
                    targetAssemblies.Add(Path.GetFileNameWithoutExtension(dll));
            }

            // allowAssetsMutation=false: strictly write only to Library/XZLua/ during build.
            var scan = XZLuaLinkScanner.RunScan(
                settings,
                writeOutputs: true,
                allowAssetsMutation: false,
                targetPlayerAssemblies: targetAssemblies,
                playerInputDirectory: inputDir);

            Debug.Log(
                $"[XZLua] Lua CS.* link scan ({mode}): files={scan.scannedFiles}, chains={scan.totalChains}, " +
                $"resolved={scan.resolvedTypes} (alreadyConfigured={scan.alreadyConfiguredTypes}, " +
                $"additional={scan.additionalPreservedTypes}), unresolved={scan.unresolvedCount}, {scan.elapsedMs}ms");

            if (scan.unresolved != null && scan.unresolved.Length > 0)
            {
                var sample = string.Join(", ", scan.unresolved.Take(10).Select(u => "CS." + u.chain + " (" + u.location + ")"));
                string msg = $"[XZLua] Lua CS.* scan found {scan.unresolved.Length} unresolved reference(s): {sample}";
                if (settings.linkScanFailOnUnresolved)
                    throw new BuildFailedException(msg);
                Debug.LogWarning(msg);
            }

            if (mode == XZLuaLinkScanMode.WarnOnly)
            {
                var missing = scan.hits.Where(h => !h.alreadyConfigured).ToArray();
                if (missing.Length > 0)
                {
                    var sample = string.Join(", ", missing.Take(15).Select(h => h.fullName + " (" + h.firstLocation + ")"));
                    Debug.LogWarning($"[XZLua] {missing.Length} C# type(s) referenced in Lua are NOT in [LuaCallCSharp]/[ReflectionUse] and may be stripped: {sample}");
                }
                return null;
            }

            if (scan.additionalPreservedTypes == 0)
                return null;

            return XZLuaLinkScanner.GetLibraryXmlFullPath();
        }
    }
}
#endif
