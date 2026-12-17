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
    /// Scans Lua scripts for static CS.* references (with block-scoped local alias tracking,
    /// _G.CS, nested '+', and closed generic CS["..."]), resolves Player C# types without
    /// touching Generator/LuaEnv, and feeds incremental ignoreIfMissing="1" rules to UnityLinker.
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
            Ident, String, Dot, Colon, Equals, Comma,
            LBracket, RBracket, LBrace, RBrace, LParen, RParen,
            KeywordLocal, KeywordFunction, KeywordDo, KeywordThen,
            KeywordRepeat, KeywordEnd, KeywordUntil, KeywordElse,
            KeywordElseIf, KeywordFor, KeywordIn,
            Other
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

        sealed class TypeIndex
        {
            public readonly Dictionary<string, List<Type>> ByDottedName = new Dictionary<string, List<Type>>(StringComparer.Ordinal);
            public readonly HashSet<string> NamespacePrefixes = new HashSet<string>(StringComparer.Ordinal);

            public static TypeIndex Build(string[] excludePrefixes, HashSet<string> targetPlayerAssemblies)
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

                foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    if (asm.IsDynamic) continue;
                    string asmName;
                    try { asmName = asm.GetName().Name; }
                    catch { continue; }
                    if (IsEditorOrIgnoredAssembly(asmName)) continue;

                    // When UnityLinker supplies the exact target-platform input directory,
                    // restrict strictly to assemblies present in that Player build.
                    if (targetPlayerAssemblies != null && targetPlayerAssemblies.Count > 0)
                    {
                        if (!targetPlayerAssemblies.Contains(asmName))
                            continue;
                    }
                    else if (compiledEditorOnlyNames != null && compiledEditorOnlyNames.Contains(asmName))
                    {
                        continue;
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
                        if (IsExcludedPrefix(full, excluded)) continue;

                        string dotted = full.Replace('+', '.');
                        idx.Add(dotted, t);
                        int tick = dotted.IndexOf('`');
                        if (tick > 0)
                            idx.Add(StripGenericArity(dotted), t);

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
                if (!string.IsNullOrEmpty(p) && name.StartsWith(p, StringComparison.Ordinal))
                    return true;
            }
            return false;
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
                if (c == '{') { tokens.Add(new Token(TokKind.LBrace, "{", line)); ++i; continue; }
                if (c == '}') { tokens.Add(new Token(TokKind.RBrace, "}", line)); ++i; continue; }
                if (c == '(') { tokens.Add(new Token(TokKind.LParen, "(", line)); ++i; continue; }
                if (c == ')') { tokens.Add(new Token(TokKind.RParen, ")", line)); ++i; continue; }
                if (c == ',') { tokens.Add(new Token(TokKind.Comma, ",", line)); ++i; continue; }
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
                    tokens.Add(new Token(ClassifyWord(ident), ident, line));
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

        /// <summary>
        /// Extract CS.* chains from Lua with minimal lexical block scoping, {} table
        /// isolation, local/parameter shadowing, `local cs = CS`, `_G.CS.*`, and
        /// closed-generic / nested '+' bracket syntax `CS["..."]`.
        /// </summary>
        public static List<(string[] chain, int line)> ExtractChainsFromLua(string luaSource)
        {
            var results = new List<(string[] chain, int line)>();
            var tokens = TokenizeLua(luaSource);
            // Scope stack: index 0 = file scope. null entry = shadowed non-CS local/parameter tombstone.
            var scopes = new List<Dictionary<string, string[]>> { new Dictionary<string, string[]>(StringComparer.Ordinal) };
            int braceDepth = 0;
            int count = tokens.Count;
            int i = 0;

            void PushScope() => scopes.Add(new Dictionary<string, string[]>(StringComparer.Ordinal));
            void PopScope() { if (scopes.Count > 1) scopes.RemoveAt(scopes.Count - 1); }
            void BindScope(string name, string[] chain, bool isLocal)
            {
                if (isLocal)
                {
                    scopes[scopes.Count - 1][name] = chain;
                    return;
                }
                for (int s = scopes.Count - 1; s >= 0; --s)
                {
                    if (scopes[s].ContainsKey(name))
                    {
                        scopes[s][name] = chain;
                        return;
                    }
                }
                scopes[0][name] = chain;
            }

            while (i < count)
            {
                var tok = tokens[i];

                // Track table constructor nesting so `{ type = CS.Foo }` never binds an alias.
                if (tok.Kind == TokKind.LBrace) { ++braceDepth; ++i; continue; }
                if (tok.Kind == TokKind.RBrace) { if (braceDepth > 0) --braceDepth; ++i; continue; }

                // Track block scopes for function / do / then / repeat / else / elseif / end / until.
                if (tok.Kind == TokKind.KeywordFunction)
                {
                    PushScope();
                    ++i;
                    // Skip optional function name (a.b:c) and capture parameter names as tombstones.
                    while (i < count && (tokens[i].Kind == TokKind.Ident || tokens[i].Kind == TokKind.Dot || tokens[i].Kind == TokKind.Colon))
                        ++i;
                    if (i < count && tokens[i].Kind == TokKind.LParen)
                    {
                        ++i;
                        while (i < count && tokens[i].Kind != TokKind.RParen)
                        {
                            if (tokens[i].Kind == TokKind.Ident)
                                scopes[scopes.Count - 1][tokens[i].Text] = null;
                            ++i;
                        }
                        if (i < count && tokens[i].Kind == TokKind.RParen) ++i;
                    }
                    continue;
                }
                if (tok.Kind == TokKind.KeywordDo || tok.Kind == TokKind.KeywordThen || tok.Kind == TokKind.KeywordRepeat)
                {
                    PushScope();
                    ++i;
                    continue;
                }
                if (tok.Kind == TokKind.KeywordElse)
                {
                    PopScope();
                    PushScope();
                    ++i;
                    continue;
                }
                if (tok.Kind == TokKind.KeywordElseIf)
                {
                    PopScope();
                    ++i;
                    continue;
                }
                if (tok.Kind == TokKind.KeywordEnd || tok.Kind == TokKind.KeywordUntil)
                {
                    PopScope();
                    ++i;
                    continue;
                }
                if (tok.Kind == TokKind.KeywordFor)
                {
                    // Bind loop induction variables into a shadowing slot inside the upcoming `do` block or current scope.
                    ++i;
                    while (i < count && tokens[i].Kind != TokKind.Equals && tokens[i].Kind != TokKind.KeywordIn &&
                           tokens[i].Kind != TokKind.KeywordDo)
                    {
                        if (tokens[i].Kind == TokKind.Ident)
                            scopes[scopes.Count - 1][tokens[i].Text] = null;
                        ++i;
                    }
                    continue;
                }

                // Local declarations & plain assignments (ONLY outside `{}` table constructors and NOT after '.'/':').
                bool isLocal = tok.Kind == TokKind.KeywordLocal;
                if (isLocal && i + 1 < count && tokens[i + 1].Kind == TokKind.KeywordFunction)
                {
                    // `local function foo(...)` shadows `foo` in outer scope before entering body.
                    if (i + 2 < count && tokens[i + 2].Kind == TokKind.Ident)
                        scopes[scopes.Count - 1][tokens[i + 2].Text] = null;
                    ++i;
                    continue;
                }

                bool canBind = braceDepth == 0 &&
                    (isLocal || !(i > 0 && (tokens[i - 1].Kind == TokKind.Dot || tokens[i - 1].Kind == TokKind.Colon)));

                if (canBind && isLocal)
                {
                    // Collect `local a, b, c [= rhs]` and mark every declared name as shadowed first.
                    int scan = i + 1;
                    var lhsNames = new List<string>();
                    while (scan < count && tokens[scan].Kind == TokKind.Ident)
                    {
                        lhsNames.Add(tokens[scan].Text);
                        scopes[scopes.Count - 1][tokens[scan].Text] = null;
                        ++scan;
                        if (scan < count && tokens[scan].Kind == TokKind.Comma) ++scan;
                        else break;
                    }
                    if (lhsNames.Count == 1 && scan < count && tokens[scan].Kind == TokKind.Equals)
                    {
                        int rhsStart = scan + 1;
                        if (TryStartRoot(tokens, rhsStart, scopes, out var rootPrefix, out int afterRoot, out int line))
                        {
                            int next = ReadChain(tokens, afterRoot, rootPrefix, line, results, out var chain, out bool endedWithColon);
                            if (chain.Length > 0)
                                results.Add((chain, line));
                            // Allow `local cs = CS` (chain.Length == 0) AND `local UE = CS.UnityEngine`
                            bool invoked = endedWithColon || (next < count && tokens[next].Kind == TokKind.LParen);
                            if (!invoked)
                                BindScope(lhsNames[0], chain, isLocal: true);
                            i = next;
                            continue;
                        }
                        i = rhsStart;
                        continue;
                    }
                    i = scan;
                    continue;
                }

                // Plain non-local assignment: `alias = CS.*` (skip member writes `obj.x = ...` and table fields).
                if (canBind && tok.Kind == TokKind.Ident && i + 2 < count && tokens[i + 1].Kind == TokKind.Equals)
                {
                    string lhsName = tok.Text;
                    int rhsStart = i + 2;
                    if (TryStartRoot(tokens, rhsStart, scopes, out var rootPrefix, out int afterRoot, out int line))
                    {
                        int next = ReadChain(tokens, afterRoot, rootPrefix, line, results, out var chain, out bool endedWithColon);
                        if (chain.Length > 0)
                            results.Add((chain, line));
                        bool invoked = endedWithColon || (next < count && tokens[next].Kind == TokKind.LParen);
                        if (!invoked)
                            BindScope(lhsName, chain, isLocal: false);
                        else
                            BindScope(lhsName, null, isLocal: false);
                        i = next;
                        continue;
                    }
                    // Overwriting a previously aliased variable with a non-CS expression clears the alias.
                    if (ResolveScopedAlias(lhsName, scopes, out _))
                        BindScope(lhsName, null, isLocal: false);
                    i = rhsStart;
                    continue;
                }

                // Standalone CS.*, _G.CS.*, or aliased expression (avoid matching after '.' or ':').
                if (!(i > 0 && (tokens[i - 1].Kind == TokKind.Dot || tokens[i - 1].Kind == TokKind.Colon)) &&
                    TryStartRoot(tokens, i, scopes, out var prefix, out int after, out int chainLine))
                {
                    int next = ReadChain(tokens, after, prefix, chainLine, results, out var chain, out _);
                    if (chain.Length > 0)
                        results.Add((chain, chainLine));
                    i = next;
                    continue;
                }

                ++i;
            }
            return results;
        }

        static bool ResolveScopedAlias(string ident, List<Dictionary<string, string[]>> scopes, out string[] prefix)
        {
            for (int s = scopes.Count - 1; s >= 0; --s)
            {
                if (scopes[s].TryGetValue(ident, out var found))
                {
                    if (found == null)
                    {
                        prefix = null;
                        return false; // Explicitly shadowed by a non-CS local/parameter
                    }
                    prefix = found;
                    return true;
                }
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

            if (name == "CS")
            {
                if (ResolveScopedAlias("CS", scopes, out var shadowed))
                {
                    prefix = shadowed;
                    nextPos = pos + 1;
                    return true;
                }
                // Check if `CS` itself was explicitly shadowed by a local tombstone
                for (int s = scopes.Count - 1; s >= 0; --s)
                    if (scopes[s].TryGetValue("CS", out var v) && v == null)
                        return false;
                prefix = Array.Empty<string>();
                nextPos = pos + 1;
                return true;
            }

            // Support `_G.CS`, `_ENV.CS`, `_G["CS"]`, `_ENV["CS"]`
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

            if (ResolveScopedAlias(name, scopes, out prefix))
            {
                nextPos = pos + 1;
                return true;
            }
            return false;
        }

        // Parse closed-generic or nested-type CLR strings inside CS["..."], e.g.
        //   "System.Collections.Generic.List`1[System.Int32]"
        //   "MyNs.Outer+Inner"
        //   "System.Collections.Generic.Dictionary`2[[System.String, mscorlib],[MyNs.Item, Assembly-CSharp]]"
        static void AppendBracketSegments(string raw, List<string> mainSegs, int line, List<(string[] chain, int line)> extraResults)
        {
            if (string.IsNullOrWhiteSpace(raw)) return;
            string trimmed = raw.Trim();

            int openBracket = trimmed.IndexOf('[');
            if (openBracket > 0 && trimmed.EndsWith("]", StringComparison.Ordinal))
            {
                string outerType = StripAssemblyQualification(trimmed.Substring(0, openBracket));
                AddDottedAndNested(outerType, mainSegs);

                string argsBody = trimmed.Substring(openBracket + 1, trimmed.Length - openBracket - 2);
                foreach (var arg in SplitGenericArguments(argsBody))
                {
                    var argSegs = new List<string>();
                    AppendBracketSegments(arg, argSegs, line, extraResults);
                    if (argSegs.Count > 0)
                        extraResults.Add((argSegs.ToArray(), line));
                }
                return;
            }

            AddDottedAndNested(StripAssemblyQualification(trimmed), mainSegs);
        }

        static string StripAssemblyQualification(string typeSpec)
        {
            int comma = typeSpec.IndexOf(',');
            return (comma > 0 ? typeSpec.Substring(0, comma) : typeSpec).Trim();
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
                else if (c == ']') --depth;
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
            while (s.StartsWith("[", StringComparison.Ordinal) && s.EndsWith("]", StringComparison.Ordinal))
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

        /// <summary>
        /// Pure-reflection discovery of [LuaCallCSharp] and [ReflectionUse] types.
        /// Deliberately NEVER touches CSObjectWrapEditor.Generator so scanning does NOT
        /// instantiate Generator's static LuaEnv or lock xlua.dll on Windows.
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
                        if (t.IsDefined(luaCallAttr, false) || t.IsDefined(reflUseAttr, false))
                        {
                            if (!string.IsNullOrEmpty(t.FullName)) configured.Add(t.FullName);
                        }
                        if (t.IsGenericTypeDefinition) continue;

                        foreach (var f in t.GetFields(staticFlags))
                        {
                            if (!f.IsDefined(luaCallAttr, false) && !f.IsDefined(reflUseAttr, false)) continue;
                            if (!typeof(IEnumerable<Type>).IsAssignableFrom(f.FieldType)) continue;
                            if (f.GetValue(null) is IEnumerable<Type> list)
                                foreach (var item in list)
                                    if (item != null && !string.IsNullOrEmpty(item.FullName)) configured.Add(item.FullName);
                        }
                        foreach (var p in t.GetProperties(staticFlags))
                        {
                            if (!p.IsDefined(luaCallAttr, false) && !p.IsDefined(reflUseAttr, false)) continue;
                            if (!typeof(IEnumerable<Type>).IsAssignableFrom(p.PropertyType)) continue;
                            var getter = p.GetGetMethod(true);
                            if (getter == null || getter.GetParameters().Length != 0) continue;
                            if (getter.Invoke(null, null) is IEnumerable<Type> list)
                                foreach (var item in list)
                                    if (item != null && !string.IsNullOrEmpty(item.FullName)) configured.Add(item.FullName);
                        }
                    }
                    catch { }
                }
            }
            return configured;
        }

        static List<string> FindLuaFiles(string projectRoot, string[] roots, string[] extensions)
        {
            var files = new SortedSet<string>(StringComparer.OrdinalIgnoreCase);
            string projectNorm = Path.GetFullPath(projectRoot).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string projectPrefix = projectNorm + Path.DirectorySeparatorChar;
            var exts = (extensions ?? new[] { ".lua", ".lua.txt" })
                .Where(e => !string.IsNullOrEmpty(e))
                .Select(e => e.StartsWith(".") ? e : "." + e)
                .ToArray();

            foreach (var relRoot in (roots ?? new[] { "Assets" }))
            {
                if (string.IsNullOrWhiteSpace(relRoot)) continue;
                string dir = Path.GetFullPath(Path.Combine(projectNorm, relRoot.Trim()));
                if (!dir.StartsWith(projectPrefix, StringComparison.OrdinalIgnoreCase) &&
                    !string.Equals(dir, projectNorm, StringComparison.OrdinalIgnoreCase))
                {
                    Debug.LogWarning("[XZLua] Skipping Lua scan folder outside project root: " + relRoot);
                    continue;
                }
                if (!Directory.Exists(dir)) continue;
                if ((File.GetAttributes(dir) & FileAttributes.ReparsePoint) != 0)
                {
                    Debug.LogWarning("[XZLua] Skipping symlinked Lua scan folder: " + relRoot);
                    continue;
                }
                foreach (var file in Directory.EnumerateFiles(dir, "*", SearchOption.AllDirectories))
                {
                    if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0) continue;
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

        public static XZLuaLinkScanReport RunScan(
            XZLuaProjectSettings settings = null,
            bool writeOutputs = true,
            bool allowAssetsMutation = false,
            HashSet<string> targetPlayerAssemblies = null)
        {
            var sw = Stopwatch.StartNew();
            settings = settings ?? XZLuaProjectSettings.Load();
            var mode = settings.GetLinkScanMode();
            string projectRoot = Path.GetFullPath(Path.Combine(Application.dataPath, ".."));

            var typeIndex = TypeIndex.Build(settings.linkScanExcludePrefixes, targetPlayerAssemblies);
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
                        if (!IsExcludedPrefix(fullChain, settings.linkScanExcludePrefixes) &&
                            !typeIndex.NamespacePrefixes.Contains(fullChain) &&
                            !unresolvedMap.ContainsKey(fullChain))
                        {
                            unresolvedMap[fullChain] = loc;
                        }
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
                File.WriteAllText(libReportFull, (JsonUtility.ToJson(report, true) + "\n").Replace("\r\n", "\n"), new UTF8Encoding(false));

                // Never mutate Assets/ mid-build (UnityLinker); only update optional Assets export on manual/UI scan.
                if (allowAssetsMutation)
                {
                    if (mode == XZLuaLinkScanMode.AutoPreserve && settings.linkScanExportToAssets && additional.Length > 0)
                    {
                        Directory.CreateDirectory(Path.GetDirectoryName(assetsXmlFull));
                        string stamped = StampOwnedXml(xml);
                        if (!File.Exists(assetsXmlFull) || IsOwnedXml(File.ReadAllText(assetsXmlFull, Encoding.UTF8)))
                        {
                            File.WriteAllText(assetsXmlFull, stamped, new UTF8Encoding(false));
                            AssetDatabase.ImportAsset(AssetsXmlRel, ImportAssetOptions.ForceSynchronousImport);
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

        static string ToUnityLinkerFullName(Type t)
        {
            // UnityLinker canonical syntax uses '/' for nested types (Mono.Cecil naming).
            return (t.FullName ?? t.Name).Replace('+', '/');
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
            var settings = XZLuaProjectSettings.Load();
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
            var settings = XZLuaProjectSettings.Load();
            var mode = settings.GetLinkScanMode();
            if (mode == XZLuaLinkScanMode.Off)
                return null;

            HashSet<string> targetAssemblies = null;
            if (data != null && !string.IsNullOrEmpty(data.inputDirectory) && Directory.Exists(data.inputDirectory))
            {
                targetAssemblies = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach (var dll in Directory.EnumerateFiles(data.inputDirectory, "*.dll", SearchOption.TopDirectoryOnly))
                    targetAssemblies.Add(Path.GetFileNameWithoutExtension(dll));
            }

            // allowAssetsMutation=false: strictly write only to Library/XZLua/ during build.
            var scan = XZLuaLinkScanner.RunScan(
                settings,
                writeOutputs: true,
                allowAssetsMutation: false,
                targetPlayerAssemblies: targetAssemblies);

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
