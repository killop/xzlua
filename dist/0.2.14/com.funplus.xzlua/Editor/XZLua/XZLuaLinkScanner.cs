#if UNITY_2022_3_OR_NEWER && !XLUA_GENERAL
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security;
using System.Security.Cryptography;
using System.Text;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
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
    /// Scans Lua scripts for static CS.* references (including local alias chains and CS["..."]),
    /// resolves them to Player C# types, and feeds incremental preserve rules to UnityLinker.
    /// </summary>
    public static class XZLuaLinkScanner
    {
        const string LibraryDir = "Library/XZLua";
        const string LibraryXmlRel = "Library/XZLua/link.lua-scan.xml";
        const string LibraryReportRel = "Library/XZLua/lua-scan-report.json";
        const string AssetsXmlRel = "Assets/XZLuaGenerated/LuaScan/link.xml";
        const string OwnedHeaderPrefix = "<!-- XZLua Lua-Scan Link ";

        enum TokKind { Ident, String, Dot, Colon, Equals, LBracket, RBracket, KeywordLocal, Other }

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

        sealed class TypeIndex
        {
            public readonly Dictionary<string, List<Type>> ByDottedName = new Dictionary<string, List<Type>>(StringComparer.Ordinal);
            public readonly HashSet<string> NamespacePrefixes = new HashSet<string>(StringComparer.Ordinal);

            public static TypeIndex Build(string[] excludePrefixes)
            {
                var idx = new TypeIndex();
                var excluded = excludePrefixes ?? Array.Empty<string>();
                foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    if (asm.IsDynamic) continue;
                    string asmName;
                    try { asmName = asm.GetName().Name; }
                    catch { continue; }
                    if (IsEditorOrIgnoredAssembly(asmName)) continue;

                    Type[] types;
                    try { types = asm.GetTypes(); }
                    catch (ReflectionTypeLoadException rtle) { types = rtle.Types; }
                    catch { continue; }
                    if (types == null) continue;

                    for (int i = 0; i < types.Length; ++i)
                    {
                        var t = types[i];
                        if (t == null) continue;
                        if (!(t.IsPublic || t.IsNestedPublic)) continue;
                        string full = t.FullName;
                        if (string.IsNullOrEmpty(full) || full.Contains("<")) continue;
                        if (IsExcluded(full, excluded)) continue;

                        // Map both exact dotted name (Nested '+' -> '.') and arity-stripped generic name.
                        string dotted = full.Replace('+', '.');
                        idx.Add(dotted, t);
                        int tick = dotted.IndexOf('`');
                        if (tick > 0)
                            idx.Add(StripGenericArity(dotted), t);

                        // Register every dot-prefix as a valid namespace/container prefix
                        // so `local UE = CS.UnityEngine` is recognized as a namespace, not unresolved.
                        int dot = dotted.IndexOf('.');
                        while (dot > 0)
                        {
                            idx.NamespacePrefixes.Add(dotted.Substring(0, dot));
                            dot = dotted.IndexOf('.', dot + 1);
                        }
                    }
                }
                return idx;
            }

            void Add(string key, Type t)
            {
                if (!ByDottedName.TryGetValue(key, out var list))
                {
                    list = new List<Type>(1);
                    ByDottedName[key] = list;
                }
                if (!list.Contains(t)) list.Add(t);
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

            static bool IsExcluded(string fullName, string[] prefixes)
            {
                for (int i = 0; i < prefixes.Length; ++i)
                {
                    string p = prefixes[i];
                    if (!string.IsNullOrEmpty(p) && fullName.StartsWith(p, StringComparison.Ordinal))
                        return true;
                }
                return false;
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

        /// <summary>Tokenize Lua 5.3 source while accurately stripping comments and string contents.</summary>
        static List<Token> TokenizeLua(string text)
        {
            var tokens = new List<Token>(Math.Max(64, text.Length / 8));
            int n = text.Length;
            int i = 0;
            int line = 1;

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
                        i = SkipLongBracketBody(text, i, eq, ref line);
                    }
                    else
                    {
                        while (i < n && text[i] != '\n') ++i;
                    }
                    continue;
                }

                // Long bracket string: [[ ... ]] or [=[ ... ]=]
                if (c == '[')
                {
                    int eq = TryLongBracketOpen(text, i);
                    if (eq >= 0)
                    {
                        int startLine = line;
                        i += eq + 2;
                        int bodyStart = i;
                        int next = SkipLongBracketBody(text, i, eq, ref line);
                        int bodyLen = Math.Max(0, next - (eq + 2) - bodyStart);
                        tokens.Add(new Token(TokKind.String, text.Substring(bodyStart, bodyLen), startLine));
                        i = next;
                        continue;
                    }
                    tokens.Add(new Token(TokKind.LBracket, "[", line));
                    ++i;
                    continue;
                }

                if (c == ']') { tokens.Add(new Token(TokKind.RBracket, "]", line)); ++i; continue; }
                if (c == '.')
                {
                    if (i + 1 < n && text[i + 1] == '.')
                    {
                        i += (i + 2 < n && text[i + 2] == '.') ? 3 : 2;
                        tokens.Add(new Token(TokKind.Other, "..", line));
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
                    if (i + 1 < n && text[i + 1] == ':') { i += 2; tokens.Add(new Token(TokKind.Other, "::", line)); }
                    else { tokens.Add(new Token(TokKind.Colon, ":", line)); ++i; }
                    continue;
                }
                if (c == '=')
                {
                    if (i + 1 < n && text[i + 1] == '=') { i += 2; tokens.Add(new Token(TokKind.Other, "==", line)); }
                    else { tokens.Add(new Token(TokKind.Equals, "=", line)); ++i; }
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
                            if (esc == '\n') ++line;
                            sb.Append(esc);
                            i += 2;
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
                    tokens.Add(new Token(ident == "local" ? TokKind.KeywordLocal : TokKind.Ident, ident, line));
                    continue;
                }

                // Skip numbers & other operators
                if (char.IsDigit(c))
                {
                    ++i;
                    while (i < n && (char.IsLetterOrDigit(text[i]) || text[i] == '_')) ++i;
                    tokens.Add(new Token(TokKind.Other, "0", line));
                    continue;
                }

                tokens.Add(new Token(TokKind.Other, c.ToString(), line));
                ++i;
            }
            return tokens;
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

        static int SkipLongBracketBody(string text, int pos, int eq, ref int line)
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
                        return j + 1;
                }
                ++i;
            }
            return n;
        }

        /// <summary>Extract CS.* chains from tokenized Lua, expanding single-file aliases like `local UE = CS.UnityEngine`.</summary>
        public static List<(string[] chain, int line)> ExtractChainsFromLua(string luaSource)
        {
            var results = new List<(string[] chain, int line)>();
            var tokens = TokenizeLua(luaSource);
            var aliases = new Dictionary<string, string[]>(StringComparer.Ordinal);
            int count = tokens.Count;
            int i = 0;

            while (i < count)
            {
                // Detect: [local] <alias> = <CS-or-alias chain>
                bool isLocal = tokens[i].Kind == TokKind.KeywordLocal;
                int lhsIdx = isLocal ? i + 1 : i;
                if (lhsIdx + 2 < count &&
                    tokens[lhsIdx].Kind == TokKind.Ident &&
                    tokens[lhsIdx + 1].Kind == TokKind.Equals &&
                    tokens[lhsIdx + 2].Kind == TokKind.Ident)
                {
                    string lhsName = tokens[lhsIdx].Text;
                    string rhsRoot = tokens[lhsIdx + 2].Text;
                    if (TryResolveRoot(rhsRoot, aliases, out var rootPrefix))
                    {
                        int chainLine = tokens[lhsIdx + 2].Line;
                        int next = ReadChain(tokens, lhsIdx + 3, rootPrefix, out var chain, out bool endedWithColon);
                        if (chain.Length > 0)
                        {
                            results.Add((chain, chainLine));
                            // Only bind alias when RHS isn't immediately invoked or called with ':'
                            if (!endedWithColon && !(next < count && tokens[next].Kind == TokKind.Other && tokens[next].Text == "("))
                                aliases[lhsName] = chain;
                        }
                        i = next;
                        continue;
                    }
                    else if (isLocal)
                    {
                        // Shadowed local variable hides any outer CS alias of the same name.
                        aliases.Remove(lhsName);
                    }
                }

                // Standalone CS.* or aliased expression (avoid matching after '.' or ':')
                if (tokens[i].Kind == TokKind.Ident &&
                    !(i > 0 && (tokens[i - 1].Kind == TokKind.Dot || tokens[i - 1].Kind == TokKind.Colon)) &&
                    TryResolveRoot(tokens[i].Text, aliases, out var prefix))
                {
                    int chainLine = tokens[i].Line;
                    int next = ReadChain(tokens, i + 1, prefix, out var chain, out _);
                    if (chain.Length > 0)
                        results.Add((chain, chainLine));
                    i = next;
                    continue;
                }

                ++i;
            }
            return results;
        }

        static bool TryResolveRoot(string ident, Dictionary<string, string[]> aliases, out string[] prefix)
        {
            if (ident == "CS")
            {
                prefix = Array.Empty<string>();
                return true;
            }
            return aliases.TryGetValue(ident, out prefix);
        }

        static int ReadChain(List<Token> tokens, int pos, string[] prefix, out string[] chain, out bool endedWithColon)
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
                    string raw = tokens[pos + 1].Text;
                    if (!string.IsNullOrEmpty(raw))
                    {
                        foreach (var part in raw.Split('.'))
                        {
                            if (!string.IsNullOrEmpty(part)) segs.Add(part);
                        }
                    }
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

        static HashSet<string> CollectConfiguredFullNames()
        {
            var configured = new HashSet<string>(StringComparer.Ordinal);
            try
            {
                var allTypes = XLua.Utils.GetAllTypes();
                Generator.GetGenConfig(allTypes);
                if (Generator.LuaCallCSharp != null)
                    foreach (var t in Generator.LuaCallCSharp)
                        if (t != null && !string.IsNullOrEmpty(t.FullName)) configured.Add(t.FullName);
                if (Generator.ReflectionUse != null)
                    foreach (var t in Generator.ReflectionUse)
                        if (t != null && !string.IsNullOrEmpty(t.FullName)) configured.Add(t.FullName);
            }
            catch (Exception ex)
            {
                Debug.LogWarning("[XZLua] LinkScanner could not inspect existing LuaCallCSharp/ReflectionUse config: " + ex.Message);
            }
            return configured;
        }

        static List<string> FindLuaFiles(string projectRoot, string[] roots, string[] extensions)
        {
            var files = new SortedSet<string>(StringComparer.OrdinalIgnoreCase);
            var exts = (extensions ?? new[] { ".lua", ".lua.txt" })
                .Where(e => !string.IsNullOrEmpty(e))
                .Select(e => e.StartsWith(".") ? e : "." + e)
                .ToArray();

            foreach (var relRoot in (roots ?? new[] { "Assets" }))
            {
                if (string.IsNullOrWhiteSpace(relRoot)) continue;
                string dir = Path.GetFullPath(Path.Combine(projectRoot, relRoot.Trim()));
                if (!Directory.Exists(dir)) continue;
                foreach (var file in Directory.EnumerateFiles(dir, "*", SearchOption.AllDirectories))
                {
                    // Skip generated/template directories and XLua built-in resources
                    string norm = file.Replace('\\', '/');
                    if (norm.IndexOf("/Editor/Template/", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                    if (norm.IndexOf("/XZLuaGenerated/", StringComparison.OrdinalIgnoreCase) >= 0) continue;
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
            return files.ToList();
        }

        public static XZLuaLinkScanReport RunScan(XZLuaProjectSettings settings = null, bool writeOutputs = true)
        {
            var sw = Stopwatch.StartNew();
            settings = settings ?? XZLuaProjectSettings.Load();
            var mode = settings.GetLinkScanMode();
            string projectRoot = Path.GetFullPath(Path.Combine(Application.dataPath, ".."));

            var typeIndex = TypeIndex.Build(settings.linkScanExcludePrefixes);
            var configured = CollectConfiguredFullNames();
            var luaFiles = FindLuaFiles(projectRoot, settings.luaSourceRoots, settings.luaFileExtensions);

            var hitsByType = new Dictionary<Type, (string firstLoc, int count)>();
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

                    List<Type> matched = null;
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
                            var t = matched[m];
                            if (hitsByType.TryGetValue(t, out var prev))
                                hitsByType[t] = (prev.firstLoc, prev.count + 1);
                            else
                                hitsByType[t] = (loc, 1);
                        }
                    }
                    else
                    {
                        string fullChain = string.Join(".", chain);
                        if (!typeIndex.NamespacePrefixes.Contains(fullChain) && !unresolvedMap.ContainsKey(fullChain))
                            unresolvedMap[fullChain] = loc;
                    }
                }
            }

            var hits = hitsByType
                .OrderBy(kv => kv.Key.Assembly.GetName().Name, StringComparer.Ordinal)
                .ThenBy(kv => kv.Key.FullName, StringComparer.Ordinal)
                .Select(kv => new XZLuaScanHit
                {
                    assembly = kv.Key.Assembly.GetName().Name,
                    fullName = kv.Key.FullName,
                    linkFullName = ToUnityLinkerFullName(kv.Key),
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
                File.WriteAllText(libXmlFull, xml, new UTF8Encoding(false));
                File.WriteAllText(libReportFull, JsonUtility.ToJson(report, true) + "\n", new UTF8Encoding(false));

                if (mode == XZLuaLinkScanMode.AutoPreserve && settings.linkScanExportToAssets && additional.Length > 0)
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(assetsXmlFull));
                    string stamped = StampOwnedXml(xml);
                    if (!File.Exists(assetsXmlFull) || IsOwnedXml(File.ReadAllText(assetsXmlFull, Encoding.UTF8)))
                        File.WriteAllText(assetsXmlFull, stamped, new UTF8Encoding(false));
                }
                else
                {
                    CleanOwnedAssetsXml(assetsXmlFull);
                }
            }

            return report;
        }

        static string ToUnityLinkerFullName(Type t)
        {
            // UnityLinker canonical syntax uses '/' for nested types (Mono.Cecil naming).
            return (t.FullName ?? t.Name).Replace('+', '/');
        }

        static string RenderLinkXml(XZLuaScanHit[] additional)
        {
            var sb = new StringBuilder();
            sb.AppendLine("<linker>");
            foreach (var grp in additional.GroupBy(h => h.assembly).OrderBy(g => g.Key, StringComparer.Ordinal))
            {
                sb.Append("  <assembly fullname=\"").Append(SecurityElement.Escape(grp.Key)).AppendLine("\">");
                foreach (var h in grp.OrderBy(x => x.linkFullName, StringComparer.Ordinal))
                {
                    sb.Append("    <type fullname=\"")
                      .Append(SecurityElement.Escape(h.linkFullName))
                      .AppendLine("\" preserve=\"all\"/>");
                }
                sb.AppendLine("  </assembly>");
            }
            sb.AppendLine("</linker>");
            return sb.ToString();
        }

        static string StampOwnedXml(string body)
        {
            using (var sha = SHA256.Create())
            {
                string hash = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(body))).Replace("-", "");
                return OwnedHeaderPrefix + hash + " -->\n" + body;
            }
        }

        static bool IsOwnedXml(string content)
        {
            int nl = content.IndexOf('\n');
            if (nl < 0) return false;
            string first = content.Substring(0, nl).TrimEnd('\r');
            string body = content.Substring(nl + 1);
            return first == StampOwnedXml(body).Split('\n')[0];
        }

        static void CleanOwnedAssetsXml(string assetsXmlFull)
        {
            if (!File.Exists(assetsXmlFull)) return;
            try
            {
                if (IsOwnedXml(File.ReadAllText(assetsXmlFull, Encoding.UTF8)))
                {
                    File.Delete(assetsXmlFull);
                    string meta = assetsXmlFull + ".meta";
                    if (File.Exists(meta)) File.Delete(meta);
                }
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
            var settings = XZLuaProjectSettings.Load();
            string modeOverride = Environment.GetEnvironmentVariable("XZ_LINK_SCAN_MODE");
            if (!string.IsNullOrEmpty(modeOverride))
            {
                settings.linkScanMode = modeOverride;
                settings.Save();
            }
            var rep = RunScan(settings, writeOutputs: true);
            Debug.Log($"XZLINKSCAN|mode={rep.mode}|files={rep.scannedFiles}|resolved={rep.resolvedTypes}|additional={rep.additionalPreservedTypes}|unresolved={rep.unresolvedCount}|ms={rep.elapsedMs}");
        }
    }

    /// <summary>
    /// Feeds auto-discovered Lua CS.* types directly to UnityLinker right before managed stripping,
    /// keeping Assets/ clean while guaranteeing zero stripped types on Medium/High stripping builds.
    /// </summary>
    internal sealed class XZLuaUnityLinkerProcessor : IUnityLinkerProcessor
    {
        public int callbackOrder => 100;

        public string GenerateAdditionalLinkXmlFile(BuildReport report, UnityLinkerBuildPipelineData data)
        {
            var settings = XZLuaProjectSettings.Load();
            var mode = settings.GetLinkScanMode();
            if (mode == XZLuaLinkScanMode.Off)
                return null;

            var scan = XZLuaLinkScanner.RunScan(settings, writeOutputs: true);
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
