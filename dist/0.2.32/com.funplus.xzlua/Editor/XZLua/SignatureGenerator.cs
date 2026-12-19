using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using ZLua.CppCodeGen;
using System.Reflection;

// Generate AOT roots for unique open signatures. This file never emits a
// type loader or mentions a method name in the generated call path.
namespace CSObjectWrapEditor
{
    static class SignatureGenerator
    {
        // A generated C# type name cannot disambiguate two assemblies exporting
        // the same full name. Reject this before mixing templates or writing files.
        internal static void CheckNames(IEnumerable<Type> exported)
        {
            var names = new Dictionary<string,Type>(StringComparer.Ordinal);
            foreach (var t in exported)
            {
                if (t == null || !t.IsVisible || t.FullName == null) continue;
                if (names.TryGetValue(t.FullName,out var other) && other != t)
                    throw new InvalidOperationException($"XZLua ambiguous export {t.FullName} in " +
                        $"{other.Assembly.GetName().Name} and {t.Assembly.GetName().Name}.");
                names[t.FullName] = t;
            }
        }

        static string Name(Type t)
        {
            if (!t.IsVisible || t.IsByRef || t.IsPointer || t.IsArray || t.IsByRefLike ||
                t.ContainsGenericParameters || t.IsNested ||
                typeof(Delegate).IsAssignableFrom(t) || t == typeof(IntPtr) || t == typeof(UIntPtr))
                return null;
            if (!t.IsGenericType) return "global::" + t.FullName;
            var arguments = t.GetGenericArguments().Select(Name).ToArray();
            if (arguments.Any(a => a == null)) return null;
            string name = t.GetGenericTypeDefinition().FullName.Split('`')[0];
            return "global::" + name + "<" + string.Join(", ", arguments) + ">";
        }

        // Optional extra C# source roots for offline tests or non-standard layouts.
        internal static string[] AdditionalSourceRoots;

        static string WrapGuard(string snippet, string guard, string indent)
        {
            return string.IsNullOrEmpty(guard)
                ? snippet
                : "#if " + guard + "\n" + indent + snippet + "\n" + indent + "#endif";
        }

        static string AndGuard(string a, string b)
        {
            if (string.IsNullOrEmpty(a)) return b;
            if (string.IsNullOrEmpty(b)) return a;
            if (string.Equals(a, b, StringComparison.Ordinal)) return a;
            return "(" + a + ") && (" + b + ")";
        }

        static string OrGuard(string a, string b)
        {
            if (string.IsNullOrEmpty(a) || string.IsNullOrEmpty(b)) return null;
            if (string.Equals(a, b, StringComparison.Ordinal)) return a;
            return "(" + a + ") || (" + b + ")";
        }

        static void AddLayout(Dictionary<string, string> layoutGuards, string snippet, string guard)
        {
            if (layoutGuards.TryGetValue(snippet, out string existing))
                layoutGuards[snippet] = OrGuard(existing, guard);
            else
                layoutGuards[snippet] = guard;
        }

        public static void Write(IEnumerable<Type> types, IEnumerable<Type> structs, string folder,
                                 Func<MethodBase, bool> excluded, Func<MemberInfo, bool> excludedField)
        {
            var exportedTypeList = types.Distinct().ToList();
            var exportedStructList = structs.Distinct().ToList();
            var editorScanner = EditorOnlySourceScanner.Create(folder, AdditionalSourceRoots, exportedTypeList, exportedStructList);
            var values = new HashSet<Type>(exportedStructList) {
                typeof(int), typeof(uint), typeof(long), typeof(ulong),
                typeof(short), typeof(ushort), typeof(byte), typeof(sbyte),
                typeof(char), typeof(decimal), typeof(double), typeof(float),
                typeof(string), typeof(bool)
            };
            var owners = new List<Owner>();
            var plans = new List<string[]>();
            var families = new Dictionary<string,int>(StringComparer.Ordinal);
            var extendedTypes = new HashSet<Type>();
            foreach (var extOwner in XLua.Utils.GetAllTypes(false))
            {
                if (extOwner == null || !extOwner.IsAbstract || !extOwner.IsSealed ||
                    !extOwner.IsDefined(typeof(System.Runtime.CompilerServices.ExtensionAttribute), false)) continue;
                try
                {
                    foreach (var extM in extOwner.GetMethods(BindingFlags.Static | BindingFlags.Public | BindingFlags.DeclaredOnly))
                    {
                        if (!extM.IsDefined(typeof(System.Runtime.CompilerServices.ExtensionAttribute), false)) continue;
                        var ps = extM.GetParameters();
                        if (ps.Length > 0 && ps[0].ParameterType != null)
                        {
                            var pt = ps[0].ParameterType;
                            if (pt.IsGenericParameter)
                            {
                                foreach (var c in pt.GetGenericParameterConstraints())
                                    if (c != null) extendedTypes.Add(c);
                            }
                            else
                            {
                                extendedTypes.Add(pt);
                            }
                        }
                    }
                }
                catch { }
            }
            var flags = BindingFlags.Public | BindingFlags.DeclaredOnly | BindingFlags.Static | BindingFlags.Instance;
            foreach (var type in exportedTypeList.Where(t => Name(t) != null).OrderBy(Name, StringComparer.Ordinal))
            {
                string owner = Name(type);
                string ownerGuard = editorScanner.GetTypeGuard(type);
                int adapters = 0;
                var members = new SortedSet<string>(StringComparer.Ordinal);
                var layoutGuards = new Dictionary<string, string>(StringComparer.Ordinal);
                var directFields = new List<string>();
                const BindingFlags allDeclared = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly | BindingFlags.Static | BindingFlags.Instance;
                var declaredCtors = type.GetConstructors(BindingFlags.Public | BindingFlags.DeclaredOnly | BindingFlags.Instance);
                bool ctorsNative = declaredCtors.Length == 0 || (declaredCtors.Length == 1 && declaredCtors[0].GetParameters().Length == 0);
                bool nativeCapable = type.IsClass && !type.IsAbstract && !type.IsGenericType && !type.IsNested &&
                    type.BaseType == typeof(object) && !typeof(UnityEngine.Object).IsAssignableFrom(type) &&
                    !typeof(Delegate).IsAssignableFrom(type) && ctorsNative &&
                    type.GetInterfaces().Length == 0 && type.GetProperties(allDeclared).Length == 0 &&
                    type.GetEvents(allDeclared).Length == 0 && type.GetNestedTypes(allDeclared).Length == 0 &&
                    !extendedTypes.Contains(type);
                bool allNativeLayouts = nativeCapable;
                if (!type.IsAbstract || !type.IsSealed)
                {
                    foreach (var f in type.GetFields(flags))
                    {
                        if (f.IsSpecialName || f.IsLiteral || f.GetRequiredCustomModifiers().Length != 0 ||
                            excludedField(f) || f.IsDefined(typeof(ObsoleteAttribute), false) ||
                            Name(f.FieldType) == null || !values.Contains(f.FieldType) ||
                            !System.Text.RegularExpressions.Regex.IsMatch(f.Name, @"^[a-zA-Z_]\w*$"))
                        {
                            // Native type discovery rejects classes with unsupported public fields,
                            // so never strip managed layouts if any field is skipped here.
                            allNativeLayouts = false;
                            continue;
                        }
                        string fieldGuard = AndGuard(editorScanner.GetMemberGuard(f), editorScanner.GetTypeGuard(f.FieldType));
                        string localFieldGuard = string.Equals(fieldGuard, ownerGuard, StringComparison.Ordinal) ? null : fieldGuard;
                        string totalFieldGuard = AndGuard(ownerGuard, fieldGuard);
                        string access = (f.IsStatic ? owner : "o") + ".@" + f.Name;
                        string value = Name(f.FieldType);
                        string get = f.IsStatic ? $"StaticGetter<{value}>(q.Translator,()=>{access})" :
                            $"Getter<{owner},{value}>(q.Translator,o=>{access})";
                        string set = f.IsStatic ? $"StaticSetter<{value}>(q.Translator,v=>{access}=v)" :
                            $"Setter<{owner},{value}>(q.Translator,(o,v)=>{access}=v)";
                        bool write = !f.IsInitOnly && !type.IsValueType;
                        adapters += write ? 2 : 1;
                        string bind = write ? $"q.Writing ? {set} : {get}" : get;
                        // For primitive instance fields the native Player already has
                        // verified offsets. Keep the exact owner/name/write test and
                        // use the shared CLR reader on misses instead of two lambdas
                        // per owner. Editor and unmodified plugins keep typed delegates.
                        if (!f.IsStatic && type.IsClass && !type.IsGenericType &&
                            !typeof(UnityEngine.Object).IsAssignableFrom(type) &&
                            !typeof(Delegate).IsAssignableFrom(type) &&
                            (f.FieldType == typeof(int) || f.FieldType == typeof(float) ||
                             f.FieldType == typeof(double) || f.FieldType == typeof(bool)))
                        {
                            string setter = write ? $"(o,v)=>{access}=v" : "null";
                            string match = $"q.Field(\"{f.Name}\",{(write?"true":"false")})";
                            string dfLine = $"if ({match}) q.ManagedField<{owner},{value}>(o=>{access},{setter});";
                            directFields.Add(WrapGuard(dfLine, localFieldGuard, "                "));
                            string layLine = $"if ({match}) {{ q.BindField<{value}>(); return; }}";
                            AddLayout(layoutGuards, layLine, totalFieldGuard);
                            continue;
                        }
                        allNativeLayouts = false;
                        string memLine = $"if (q.Field(\"{f.Name}\",{(write?"true":"false")})) {{ if (q.Translator != null) q.Accessor = {bind}; return; }}";
                        members.Add(WrapGuard(memLine, localFieldGuard, "                "));
                    }
                }
                if (!type.IsValueType)
                {
                    foreach (var e in type.GetEvents(flags))
                    {
                        if (excludedField(e) || e.GetAddMethod() == null || e.GetAddMethod().IsStatic ||
                            e.IsDefined(typeof(ObsoleteAttribute), false)) continue;
                        string eventGuard = AndGuard(ownerGuard, AndGuard(editorScanner.GetMemberGuard(e), editorScanner.GetTypeGuard(e.EventHandlerType)));
                        // The same generated index validates Player event names
                        // without materializing EventInfo for every owner.
                        if (e.GetRemoveMethod() != null && !e.GetRemoveMethod().IsStatic &&
                            System.Text.RegularExpressions.Regex.IsMatch(e.Name, @"^[a-zA-Z_]\w*$"))
                        {
                            string evNameLine = $"if (q.Kind == Operation.EventName && q.Name == \"{e.Name}\") {{ q.Found = true; return; }}";
                            AddLayout(layoutGuards, evNameLine, eventGuard);
                        }
                        // Native types always materialize events to C# EventPlan, so never
                        // strip Operation.Event layouts (including Action) under NativeOnly.
                        allNativeLayouts = false;
                        var handler = e.EventHandlerType;
                        string argument = null;
                        if (handler == typeof(Action)) argument = "global::System.Action";
                        else if (handler.IsGenericType && handler.GetGenericTypeDefinition() == typeof(Action<>) &&
                            Name(handler.GetGenericArguments()[0]) != null)
                        {
                            argument = "global::System.Action<" + Name(handler.GetGenericArguments()[0]) + ">";
                        }
                        if (argument != null)
                        {
                            string evLine = $"if (q.Kind == Operation.Event && q.A == typeof({argument}))\n" +
                                $"            {{\n                q.Event = BindEvent<O,{argument}>(q.Method);\n                return;\n            }}";
                            AddLayout(layoutGuards, evLine, eventGuard);
                        }
                    }
                }
                if (values.Contains(type) && type.IsValueType && !type.IsEnum)
                {
                    foreach (var ctor in type.GetConstructors())
                    {
                        var args = ctor.GetParameters();
                        if (args.Length != 3 || excluded(ctor) || ctor.IsDefined(typeof(ObsoleteAttribute), false) ||
                            args.Any(a => !values.Contains(a.ParameterType) || Name(a.ParameterType)==null)) continue;
                        string ctorGuard = editorScanner.GetMemberGuard(ctor);
                        foreach (var a in args) ctorGuard = AndGuard(ctorGuard, editorScanner.GetTypeGuard(a.ParameterType));
                        string localCtorGuard = string.Equals(ctorGuard, ownerGuard, StringComparison.Ordinal) ? null : ctorGuard;
                        var names = args.Select(a => Name(a.ParameterType)).ToArray();
                        string ctorLine = $"if (q.Kind == Operation.Constructor && q.A == typeof({names[0]}) && q.B == typeof({names[1]}) && q.C == typeof({names[2]}))\n" +
                            $"                {{\n                    q.Constructor = Create<{string.Join(", ",names)}, {owner}>(q.Translator,(a,b,c) => new {owner}(a,b,c));\n                    return;\n                }}";
                        members.Add(WrapGuard(ctorLine, localCtorGuard, "                "));
                    }
                }
                var seenMethodNames = new HashSet<string>(StringComparer.Ordinal);
                foreach (var m in type.GetMethods(flags))
                {
                    if (m.IsStatic || m.IsVirtual || m.IsGenericMethod ||
                        (!m.IsSpecialName && !seenMethodNames.Add(m.Name)))
                        allNativeLayouts = false;
                    if ((!m.IsStatic && type.IsValueType) || m.IsGenericMethod || m.IsDefined(typeof(ObsoleteAttribute), false) || excluded(m))
                    {
                        allNativeLayouts = false;
                        continue;
                    }
                    var args = m.GetParameters();
                    if (args.Length + (m.IsStatic ? 0 : 1) > 4)
                    {
                        allNativeLayouts = false;
                        continue;
                    }
                    // Only the declared params tail supports an array slot.
                    // Keep its CLR type in the key, not the expanded element.
                    Type rest = args.Length > 0 && ZLua.Emit.ParamsArrayUtil.IsParamsParameter(args[args.Length-1])
                        ? args[args.Length-1].ParameterType : null;
                    if (rest != null && (!rest.IsArray || rest.GetArrayRank() != 1 || m.ReturnType == rest ||
                        args.Take(args.Length-1).Any(p => p.ParameterType == rest)))
                    {
                        allNativeLayouts = false;
                        continue;
                    }
                    Type Element(Type t) => t == rest ? t.GetElementType() : t;
                    string Argument(Type t) => t == rest ? Name(Element(t)) + "[]" : Name(t);
                    var layout = args.Select(a => a.ParameterType).ToList();
                    bool pair = !m.IsStatic && args.Length == 2 && args[1].IsOut && !args[1].IsIn
                        && args[1].ParameterType.IsByRef && !args[0].ParameterType.IsByRef
                        && m.ReturnType != typeof(void);
                    if (pair) layout[1] = layout[1].GetElementType();
                    if (!m.IsStatic) layout.Insert(0, type);
                    if (m.ReturnType != typeof(void)) layout.Add(m.ReturnType);
                    if (layout.Select(Element).Any(t => t == null || Name(t) == null || (!values.Contains(t) && (t.IsValueType || t.IsInterface))))
                    {
                        allNativeLayouts = false;
                        continue;
                    }
                    string methodGuard = AndGuard(ownerGuard, AndGuard(editorScanner.GetMemberGuard(m), editorScanner.GetTypeGuard(m.ReturnType)));
                    foreach (var a in args) methodGuard = AndGuard(methodGuard, editorScanner.GetTypeGuard(a.ParameterType));
                    // Only parameterize the open receiver. Concrete argument types,
                    // output direction and the selected MethodInfo are never erased.
                    bool nativeAction = !m.IsStatic && !m.IsVirtual && !m.IsSpecialName &&
                        !m.Name.StartsWith("add_", StringComparison.Ordinal) &&
                        !m.Name.StartsWith("remove_", StringComparison.Ordinal) &&
                        !m.Name.StartsWith("op_", StringComparison.Ordinal) &&
                        m.ReturnType == typeof(void) && !pair && rest == null && args.Length <= 1 &&
                        (args.Length == 0 || (!args[0].IsOptional && !args[0].IsOut && !args[0].ParameterType.IsByRef &&
                            (args[0].ParameterType == typeof(int) || args[0].ParameterType == typeof(float) ||
                             args[0].ParameterType == typeof(double))));
                    if (!nativeAction) allNativeLayouts = false;
                    var names = layout.Select(Argument).ToArray();
                    if (!m.IsStatic) names[0] = "O";
                    string name = pair ? "ResultPair" : m.ReturnType == typeof(void) ? "Procedure" : "Function";
                    if (names.Length != 0) name += "<" + string.Join(", ", names) + ">";
                    var result = m.ReturnType == typeof(void) ? "void" : Name(m.ReturnType);
                    if (m.ReturnType != typeof(void)) layout.RemoveAt(layout.Count - 1);
                    string Slot(int i) => i >= layout.Count ? "null" :
                        "typeof(" + Argument(layout[i]) + ")" + (pair && i == 2 ? ".MakeByRefType()" : "");
                    string condition = m.IsStatic ? "Operation.Static && q.A == " + Slot(0) : "Operation.Instance";
                    string layEntry = $"if (q.Kind == {condition} && q.B == {Slot(1)} && q.Result == typeof({result}) && q.C == {Slot(2)} && q.D == {Slot(3)})\n" +
                        "            {\n                if (q.Probe) q.Found = true; else q.Factory = " + name + ";\n                return;\n            }";
                    AddLayout(layoutGuards, layEntry, methodGuard);
                }
                var layouts = new SortedSet<string>(StringComparer.Ordinal);
                foreach (var kv in layoutGuards)
                    layouts.Add(WrapGuard(kv.Key, kv.Value, "            "));
                // Keep Find entries and shared Layout<O> open-delegate factories available even for
                // native-capable classes so EnableNativeFastPath=false, ABI probe fallback,
                // private_accessible, and hook misses never degrade to boxing MethodInfo.Invoke.
                // Only per-owner ManagedField lambdas are conditionally compiled under XZLUA_MANAGED_FIELDS.
                bool nativeOnly = false;
                int layoutId = -1;
                if (layouts.Count != 0)
                {
                    string body = string.Join("\n            ",layouts);
                    if (!families.TryGetValue(body,out int id))
                    {
                        id = families.Count;
                        families.Add(body,id);
                        plans.Add(layouts.ToArray());
                    }
                    layoutId = id;
                    // Static classes cannot be CLR generic arguments.
                    string receiver = type.IsAbstract && type.IsSealed ? "object" : owner;
                    members.Add($"Layout{id}<{receiver}>(ref q);");
                }
                if (members.Count != 0)
                    owners.Add(new Owner { Name=owner, Key=Key(type), Adapters=adapters, Fields=directFields,
                        NativeOnly=nativeOnly, Guard=ownerGuard, LayoutId=layoutId,
                        Body=string.Join("\n                ",members.OrderBy(x=>x.StartsWith("Layout",StringComparison.Ordinal))) });
            }
            var code = new CodeWriter();
            code.WriteLine("// Generated by XZLua. Open delegate signatures only.");
            // Conditional calls and their CLR field lambdas are removed by
            // the C# compiler only for a Player with the matching native ABI.
            bool native = typeof(XLua.SignatureCalls).Assembly.GetType("XLua.NativeSignature") != null;
            if (native) code.WriteLine("#if !ENABLE_IL2CPP || !((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX || UNITY_STANDALONE_LINUX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) || !UNITY_2022_3_OR_NEWER || (UNITY_2023_1_OR_NEWER && !XZLUA_FORCE_NATIVE_ABI) || UNITY_EDITOR || HOTFIX_ENABLE");
            code.WriteLine("#define XZLUA_MANAGED_FIELDS");
            if (native) code.WriteLine("#endif");
            code.WriteLine("using System;");
            code.WriteLine("namespace XLua");
            Open(code);
            code.WriteLine("[UnityEngine.Scripting.Preserve]");
            code.WriteLine("internal sealed partial class XZLuaModule : SignatureCalls");
            Open(code);
            code.WriteLine("[UnityEngine.Scripting.Preserve] public XZLuaModule() {}");
            code.WriteLine("protected override int Protocol => " + XLua.SignatureCalls.ProtocolVersion + ";");
            var sorted = owners.OrderBy(x=>x.Key,StringComparer.Ordinal).ToArray();
            var managedLayouts = new HashSet<int>();
            foreach (var item in sorted)
                if (!item.NativeOnly && item.LayoutId >= 0) managedLayouts.Add(item.LayoutId);
            EmitIndex(code,sorted,0,sorted.Length,"Find",true);
            EmitLayouts(code,plans,managedLayouts);
            Close(code);
            Close(code);
            Directory.CreateDirectory(folder);
            code.Save(Path.Combine(folder,"XZSignatures.g.cs"));
        }

        // Families may partially overlap. Group identical tests by the exact
        // set of families using them. Each open signature gets one definition,
        // and a family never sees another owner's unsupported operations.
        static void EmitLayouts(CodeWriter code, List<string[]> plans, HashSet<int> managedLayouts)
        {
            var users = new SortedDictionary<string,List<int>>(StringComparer.Ordinal);
            for (int i=0; i<plans.Count; ++i)
                foreach (var test in plans[i])
                {
                    if (!users.TryGetValue(test,out var ids)) users.Add(test,ids=new List<int>());
                    ids.Add(i);
                }

            var bodies = plans.Select(_ => new List<string>()).ToList();
            var usedByManaged = new HashSet<int>(managedLayouts);
            foreach (var block in users.GroupBy(p => string.Join(",",p.Value),StringComparer.Ordinal))
            {
                var ids = block.First().Value;
                int target = ids[0];
                if (ids.Count > 1)
                {
                    target = bodies.Count;
                    bodies.Add(new List<string>());
                    foreach (int id in ids)
                    {
                        bodies[id].Add($"Layout{target}<O>(ref q);");
                        if (managedLayouts.Contains(id)) usedByManaged.Add(target);
                    }
                }
                bodies[target].AddRange(block.Select(p=>p.Key));
            }
            for (int i=0; i<bodies.Count; ++i)
            {
                bool conditional = !usedByManaged.Contains(i);
                if (conditional) code.WriteLine("#if XZLUA_MANAGED_FIELDS");
                code.WriteLine($"static void Layout{i}<O>(ref Lookup q)");
                Open(code);
                // All tests are mutually exclusive on kind, inputs and result.
                code.WriteLine(string.Join("\n            ",bodies[i]));
                Close(code);
                if (conditional) code.WriteLine("#endif");
            }
        }

        static void Open(CodeWriter code)
        {
            code.WriteLine("{");
            code.IncreaseIndent();
        }

        static void Close(CodeWriter code)
        {
            code.DecreaseIndent();
            code.WriteLine("}");
        }

        sealed class Owner { internal string Name, Key, Body, Guard; internal List<string> Fields; internal int Adapters; internal bool NativeOnly; internal int LayoutId; }

        // Roslyn places non-capturing lambdas and their cached delegates on a
        // single helper type per containing type. IL2CPP stores both counts as
        // ushort. Split large subtrees before reaching that metadata limit.
        const int AdapterLimit = 48 * 1024;

        // The sort key is for navigation only. Do not depend on assembly versions
        // in a closed generic's FullName, or use a string as proof of identity.
        static string Key(Type t) => (t.IsGenericType ? t.GetGenericTypeDefinition() : t).FullName;

        static bool AllNativeOnly(Owner[] items, int start, int end)
        {
            if (start >= end) return false;
            for (int i = start; i < end; ++i)
                if (!items[i].NativeOnly) return false;
            return true;
        }

        static void EmitIndex(CodeWriter code, Owner[] items, int start, int end, string method, bool root, bool nested = false, bool insideManaged = false)
        {
            bool allNative = !insideManaged && AllNativeOnly(items, start, end);
            bool wrapMethod = !root && allNative;
            if (wrapMethod) code.WriteLine("#if XZLUA_MANAGED_FIELDS");
            if (nested)
            {
                code.WriteLine($"static class Page{method}");
                Open(code);
            }
            string visibility = nested ? "internal " : "";
            int adapters = 0;
            for (int i=start; i<end; ++i) adapters += items[i].Adapters;
            bool split = adapters > AdapterLimit;
            code.WriteLine(root ? "protected override void Find(ref Lookup q)" :
                $"{visibility}static void {method}(ref Lookup q, string key)");
            Open(code);
            bool wrapBody = root && allNative;
            if (wrapBody) code.WriteLine("#if XZLUA_MANAGED_FIELDS");
            bool childManaged = insideManaged || allNative;
            if ((end-start > 24 || split) && items[start].Key != items[end-1].Key)
            {
                int pivot = (start+end)/2;
                while (pivot > start && items[pivot].Key == items[pivot-1].Key) --pivot;
                if (pivot == start)
                    while (items[pivot].Key == items[start].Key) ++pivot;
                if (root) code.WriteLine("string key = TypeKey(q.Owner.IsGenericType ? q.Owner.GetGenericTypeDefinition() : q.Owner);");
                string left = "Before" + pivot, right = "After" + pivot;
                string Call(string target) => (split ? "Page" + target + "." : "") + target + "(ref q,key);";
                bool leftNative = !childManaged && AllNativeOnly(items, start, pivot);
                bool rightNative = !childManaged && AllNativeOnly(items, pivot, end);
                if (leftNative)
                {
                    code.WriteLine($"if (string.CompareOrdinal(key,\"{items[pivot].Key}\") < 0)");
                    Open(code);
                    code.WriteLine("#if XZLUA_MANAGED_FIELDS");
                    code.WriteLine(Call(left));
                    code.WriteLine("#endif");
                    Close(code);
                }
                else code.WriteLine($"if (string.CompareOrdinal(key,\"{items[pivot].Key}\") < 0) {Call(left)}");
                if (rightNative)
                {
                    code.WriteLine("else");
                    Open(code);
                    code.WriteLine("#if XZLUA_MANAGED_FIELDS");
                    code.WriteLine(Call(right));
                    code.WriteLine("#endif");
                    Close(code);
                }
                else code.WriteLine($"else {Call(right)}");
                if (wrapBody) code.WriteLine("#endif");
                Close(code);
                if (wrapBody) code.WriteLine("#if XZLUA_MANAGED_FIELDS");
                EmitIndex(code,items,start,pivot,left,false,split,childManaged);
                EmitIndex(code,items,pivot,end,right,false,split,childManaged);
                if (wrapBody) code.WriteLine("#endif");
            }
            else
            {
                if (adapters > ushort.MaxValue - 2)
                    throw new InvalidOperationException($"Too many generated accessors on {items[start].Key} for IL2CPP metadata.");
                for (int i=start;i<end;++i)
                {
                    var item=items[i];
                    bool wrapGuard = !string.IsNullOrEmpty(item.Guard);
                    bool wrapItem = !childManaged && item.NativeOnly;
                    if (wrapGuard) code.WriteLine("#if " + item.Guard);
                    if (wrapItem) code.WriteLine("#if XZLUA_MANAGED_FIELDS");
                    code.WriteLine($"if (q.Owner == typeof({item.Name}))");
                    Open(code);
                    if (item.Fields.Count != 0)
                    {
                        if (!childManaged && !wrapItem) code.WriteLine("#if XZLUA_MANAGED_FIELDS");
                        foreach (var field in item.Fields) code.WriteLine(field);
                        if (!childManaged && !wrapItem) code.WriteLine("#endif");
                    }
                    code.WriteLine(item.Body);
                    code.WriteLine("return;");
                    Close(code);
                    if (wrapItem) code.WriteLine("#endif");
                    if (wrapGuard) code.WriteLine("#endif");
                }
                if (wrapBody) code.WriteLine("#endif");
                Close(code);
            }
            if (nested) Close(code);
            if (wrapMethod) code.WriteLine("#endif");
        }

        // Lightweight C# preprocessor + declaration scanner used at Editor code-generation
        // time to detect types and members that only compile when UNITY_EDITOR is defined,
        // so XZSignatures.g.cs wraps them in #if UNITY_EDITOR and never breaks Player builds.
        sealed class EditorOnlySourceScanner
        {
            readonly Dictionary<string, string> typeGuards = new Dictionary<string, string>(StringComparer.Ordinal);
            readonly Dictionary<string, string> memberGuards = new Dictionary<string, string>(StringComparer.Ordinal);

            static readonly HashSet<string> TypeKeywords = new HashSet<string>(StringComparer.Ordinal) {
                "class", "struct", "interface", "enum", "record"
            };
            static readonly HashSet<string> Modifiers = new HashSet<string>(StringComparer.Ordinal) {
                "public", "private", "protected", "internal", "static", "readonly", "volatile",
                "const", "virtual", "override", "abstract", "sealed", "extern", "unsafe", "new",
                "async", "partial", "ref", "required", "fixed", "event", "file", "scoped"
            };

            static readonly HashSet<string> ParamModifiers = new HashSet<string>(StringComparer.Ordinal) {
                "this", "params", "ref", "out", "in", "scoped", "readonly"
            };
            static readonly Dictionary<string, string> BuiltinTypeMap = new Dictionary<string, string>(StringComparer.Ordinal) {
                ["bool"] = "Boolean", ["byte"] = "Byte", ["sbyte"] = "SByte",
                ["short"] = "Int16", ["ushort"] = "UInt16", ["int"] = "Int32", ["uint"] = "UInt32",
                ["long"] = "Int64", ["ulong"] = "UInt64", ["float"] = "Single", ["double"] = "Double",
                ["decimal"] = "Decimal", ["char"] = "Char", ["string"] = "String", ["object"] = "Object",
                ["nint"] = "IntPtr", ["nuint"] = "UIntPtr", ["dynamic"] = "Object",
            };

            static bool IsEditorOnlySymbol(string sym)
            {
                return string.Equals(sym, "UNITY_EDITOR", StringComparison.Ordinal) ||
                       (sym != null && sym.StartsWith("UNITY_EDITOR_", StringComparison.Ordinal));
            }

            static void RecordGuard(Dictionary<string, string> map, string key, string guard)
            {
                if (map.TryGetValue(key, out string existing))
                    map[key] = OrGuard(existing, guard);
                else
                    map[key] = guard;
            }

            static bool IsSystemAssemblyName(string name)
            {
                if (string.IsNullOrEmpty(name)) return true;
                return string.Equals(name, "mscorlib", StringComparison.OrdinalIgnoreCase) ||
                       string.Equals(name, "netstandard", StringComparison.OrdinalIgnoreCase) ||
                       string.Equals(name, "System", StringComparison.OrdinalIgnoreCase) ||
                       name.StartsWith("System.", StringComparison.OrdinalIgnoreCase) ||
                       name.StartsWith("Microsoft.", StringComparison.OrdinalIgnoreCase) ||
                       name.StartsWith("Mono.", StringComparison.OrdinalIgnoreCase) ||
                       name.StartsWith("UnityEngine", StringComparison.OrdinalIgnoreCase);
            }

            static void CollectExportedAssemblies(IEnumerable<Type> exportedTypes, IEnumerable<Type> exportedStructs,
                HashSet<Assembly> assemblies, HashSet<string> asmNames)
            {
                var visited = new HashSet<Type>();
                void VisitType(Type t)
                {
                    if (t == null || t.IsGenericParameter || !visited.Add(t)) return;
                    if (t.IsArray || t.IsByRef || t.IsPointer) { VisitType(t.GetElementType()); return; }
                    if (t.IsGenericType && !t.IsGenericTypeDefinition)
                    {
                        VisitType(t.GetGenericTypeDefinition());
                        foreach (var ga in t.GetGenericArguments()) VisitType(ga);
                    }
                    if (t.DeclaringType != null) VisitType(t.DeclaringType);
                    var asm = t.Assembly;
                    if (asm == null) return;
                    string an = asm.GetName().Name;
                    if (IsSystemAssemblyName(an)) return;
                    if (assemblies.Add(asm)) asmNames.Add(an);
                }

                const BindingFlags bf = BindingFlags.Public | BindingFlags.DeclaredOnly | BindingFlags.Static | BindingFlags.Instance;
                if (exportedStructs != null)
                    foreach (var s in exportedStructs) VisitType(s);
                if (exportedTypes != null)
                {
                    foreach (var t in exportedTypes)
                    {
                        VisitType(t);
                        if (t == null) continue;
                        try
                        {
                            foreach (var f in t.GetFields(bf)) VisitType(f.FieldType);
                            foreach (var e in t.GetEvents(bf)) VisitType(e.EventHandlerType);
                            foreach (var c in t.GetConstructors(BindingFlags.Public | BindingFlags.DeclaredOnly | BindingFlags.Instance))
                                foreach (var p in c.GetParameters()) VisitType(p.ParameterType);
                            foreach (var m in t.GetMethods(bf))
                            {
                                VisitType(m.ReturnType);
                                foreach (var p in m.GetParameters()) VisitType(p.ParameterType);
                            }
                        }
                        catch { }
                    }
                }
            }

            static bool TryDiscoverUnityEditorSources(HashSet<Assembly> exportedAssemblies, HashSet<string> exportedAsmNames,
                List<string> extraRoots, List<string> extraFiles)
            {
                bool foundPipeline = false;
                if (exportedAsmNames == null || exportedAsmNames.Count == 0) return false;
                try
                {
                    var cpType = Type.GetType("UnityEditor.Compilation.CompilationPipeline, UnityEditor");
                    var getAsms = cpType?.GetMethod("GetAssemblies", BindingFlags.Public | BindingFlags.Static, null, Type.EmptyTypes, null);
                    if (getAsms != null)
                    {
                        var compiled = getAsms.Invoke(null, null) as Array;
                        if (compiled != null)
                        {
                            foundPipeline = true;
                            for (int i = 0; i < compiled.Length; ++i)
                            {
                                var item = compiled.GetValue(i);
                                if (item == null) continue;
                                var it = item.GetType();
                                string asmName = it.GetProperty("name")?.GetValue(item, null) as string;
                                if (string.IsNullOrEmpty(asmName) || !exportedAsmNames.Contains(asmName)) continue;
                                if (it.GetProperty("sourceFiles")?.GetValue(item, null) is string[] files)
                                {
                                    for (int j = 0; j < files.Length; ++j)
                                    {
                                        string sf = files[j];
                                        if (!string.IsNullOrEmpty(sf) && sf.EndsWith(".cs", StringComparison.OrdinalIgnoreCase))
                                            extraFiles.Add(sf);
                                    }
                                }
                            }
                        }
                    }
                }
                catch { }

                try
                {
                    var pkgInfoType = Type.GetType("UnityEditor.PackageManager.PackageInfo, UnityEditor");
                    var findForAsm = pkgInfoType?.GetMethod("FindForAssembly", BindingFlags.Public | BindingFlags.Static, null, new[] { typeof(Assembly) }, null);
                    if (findForAsm != null && exportedAssemblies != null)
                    {
                        foreach (var asm in exportedAssemblies)
                        {
                            object info = findForAsm.Invoke(null, new object[] { asm });
                            if (info == null) continue;
                            string resolved = info.GetType().GetProperty("resolvedPath")?.GetValue(info, null) as string;
                            if (!string.IsNullOrEmpty(resolved) && Directory.Exists(resolved))
                                extraRoots.Add(resolved);
                        }
                    }
                }
                catch { }

                return foundPipeline;
            }

            public static EditorOnlySourceScanner Create(string outputFolder, string[] extraRoots,
                IEnumerable<Type> exportedTypes = null, IEnumerable<Type> exportedStructs = null)
            {
                var scanner = new EditorOnlySourceScanner();
                var exportedAssemblies = new HashSet<Assembly>();
                var exportedAsmNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                CollectExportedAssemblies(exportedTypes, exportedStructs, exportedAssemblies, exportedAsmNames);

                var unityRoots = new List<string>();
                var unityFiles = new List<string>();
                bool hasUnityPipeline = TryDiscoverUnityEditorSources(exportedAssemblies, exportedAsmNames, unityRoots, unityFiles);

                var roots = DiscoverSourceRoots(outputFolder, extraRoots, includePackageCacheFallback: !hasUnityPipeline);
                foreach (var ur in unityRoots)
                {
                    try
                    {
                        string full = Path.GetFullPath(ur).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                        if (Directory.Exists(full) && !roots.Contains(full, StringComparer.OrdinalIgnoreCase))
                            roots.Add(full);
                    }
                    catch { }
                }
                if (roots.Count == 0 && unityFiles.Count == 0) return scanner;

                string excludeDir = null;
                if (!string.IsNullOrEmpty(outputFolder))
                {
                    try { excludeDir = Path.GetFullPath(outputFolder).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar; }
                    catch { excludeDir = null; }
                }

                var rawTypes = new Dictionary<string, string>(StringComparer.Ordinal);
                var guardedPartialTypes = new Dictionary<string, string>(StringComparer.Ordinal);
                var partialTypes = new Dictionary<string, string>(StringComparer.Ordinal);
                var rawMembers = new Dictionary<string, string>(StringComparer.Ordinal);
                var otherFiles = new List<string>();
                var seenFiles = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

                void ProcessCandidateFile(string file)
                {
                    if (string.IsNullOrEmpty(file)) return;
                    string full;
                    try { full = Path.GetFullPath(file); }
                    catch { return; }
                    if (excludeDir != null && full.StartsWith(excludeDir, StringComparison.OrdinalIgnoreCase)) return;
                    if (!seenFiles.Add(full) || !File.Exists(full)) return;
                    string text;
                    try { text = File.ReadAllText(full); }
                    catch { return; }
                    if (text.IndexOf("UNITY_EDITOR", StringComparison.Ordinal) < 0)
                    {
                        otherFiles.Add(full);
                        return;
                    }
                    ScanFile(text, rawTypes, guardedPartialTypes, partialTypes, rawMembers);
                }

                for (int i = 0; i < unityFiles.Count; ++i)
                    ProcessCandidateFile(unityFiles[i]);

                foreach (var root in roots)
                {
                    foreach (var file in EnumerateCsFiles(root, excludeDir))
                        ProcessCandidateFile(file);
                }

                // If a partial type was declared inside a guarded branch or has any guarded member,
                // scan non-UNITY_EDITOR files mentioning its simple name so unconditional partial
                // declarations and sibling overloads are recorded cleanly.
                if ((guardedPartialTypes.Count > 0 || partialTypes.Count > 0) && otherFiles.Count > 0)
                {
                    var pending = new Dictionary<string, string>(StringComparer.Ordinal);
                    foreach (var kv in guardedPartialTypes)
                        if (rawTypes.TryGetValue(kv.Key, out string g) && !string.IsNullOrEmpty(g))
                            pending[kv.Key] = kv.Value;
                    foreach (var kv in rawMembers)
                    {
                        if (string.IsNullOrEmpty(kv.Value)) continue;
                        int sep = kv.Key.IndexOf("::", StringComparison.Ordinal);
                        if (sep <= 0) continue;
                        string owner = kv.Key.Substring(0, sep);
                        if (partialTypes.TryGetValue(owner, out string sn) && !pending.ContainsKey(owner))
                            pending[owner] = sn;
                    }

                    if (pending.Count > 0)
                    {
                        var simpleNames = new HashSet<string>(pending.Values, StringComparer.Ordinal);
                        var dummyP = new Dictionary<string, string>(StringComparer.Ordinal);
                        var dummyAllP = new Dictionary<string, string>(StringComparer.Ordinal);
                        foreach (var file in otherFiles)
                        {
                            string text;
                            try { text = File.ReadAllText(file); }
                            catch { continue; }
                            bool maybeHit = false;
                            foreach (var sn in simpleNames)
                            {
                                if (text.IndexOf(sn, StringComparison.Ordinal) >= 0) { maybeHit = true; break; }
                            }
                            if (!maybeHit) continue;
                            ScanFile(text, rawTypes, dummyP, dummyAllP, rawMembers);
                        }
                    }
                }

                foreach (var kv in rawTypes)
                    if (!string.IsNullOrEmpty(kv.Value))
                        scanner.typeGuards[kv.Key] = kv.Value;
                // Retain null entries in memberGuards so exact-signature lookup distinguishes
                // "seen as unconditional runtime overload" from "never seen in scanned files".
                foreach (var kv in rawMembers)
                    scanner.memberGuards[kv.Key] = kv.Value;

                return scanner;
            }

            static List<string> DiscoverSourceRoots(string outputFolder, string[] extraRoots, bool includePackageCacheFallback)
            {
                var result = new List<string>();
                var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                void AddDir(string d)
                {
                    if (string.IsNullOrEmpty(d)) return;
                    try
                    {
                        string full = Path.GetFullPath(d).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                        if (Directory.Exists(full) && seen.Add(full)) result.Add(full);
                    }
                    catch { }
                }

                if (extraRoots != null)
                {
                    foreach (var r in extraRoots) AddDir(r);
                }

                if (!string.IsNullOrEmpty(outputFolder))
                {
                    try
                    {
                        string cur = Path.GetFullPath(outputFolder);
                        while (!string.IsNullOrEmpty(cur))
                        {
                            string name = Path.GetFileName(cur);
                            string parent = Path.GetDirectoryName(cur);
                            if (string.Equals(name, "Assets", StringComparison.OrdinalIgnoreCase) &&
                                !string.IsNullOrEmpty(parent) && Directory.Exists(Path.Combine(parent, "ProjectSettings")))
                            {
                                AddDir(cur);
                                string pkgs = Path.Combine(parent, "Packages");
                                if (Directory.Exists(pkgs)) AddDir(pkgs);
                                if (includePackageCacheFallback)
                                {
                                    string pkgCache = Path.Combine(parent, "Library", "PackageCache");
                                    if (Directory.Exists(pkgCache)) AddDir(pkgCache);
                                }
                                break;
                            }
                            if (Directory.Exists(Path.Combine(cur, "Assets")) &&
                                Directory.Exists(Path.Combine(cur, "ProjectSettings")))
                            {
                                AddDir(Path.Combine(cur, "Assets"));
                                string pkgs = Path.Combine(cur, "Packages");
                                if (Directory.Exists(pkgs)) AddDir(pkgs);
                                if (includePackageCacheFallback)
                                {
                                    string pkgCache = Path.Combine(cur, "Library", "PackageCache");
                                    if (Directory.Exists(pkgCache)) AddDir(pkgCache);
                                }
                                break;
                            }
                            if (parent == cur) break;
                            cur = parent;
                        }
                    }
                    catch { }
                }
                return result;
            }

            static IEnumerable<string> EnumerateCsFiles(string root, string excludeDir)
            {
                var stack = new Stack<string>();
                stack.Push(root);
                while (stack.Count > 0)
                {
                    string dir = stack.Pop();
                    string dirNorm = dir.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
                    if (excludeDir != null && dirNorm.StartsWith(excludeDir, StringComparison.OrdinalIgnoreCase))
                        continue;

                    string[] files;
                    try { files = Directory.GetFiles(dir, "*.cs"); }
                    catch { continue; }
                    for (int i = 0; i < files.Length; ++i) yield return files[i];

                    string[] subdirs;
                    try { subdirs = Directory.GetDirectories(dir); }
                    catch { continue; }
                    for (int i = 0; i < subdirs.Length; ++i)
                    {
                        string subName = Path.GetFileName(subdirs[i]);
                        if (string.IsNullOrEmpty(subName) || subName[0] == '.' ||
                            subName.EndsWith("~", StringComparison.Ordinal) ||
                            string.Equals(subName, "obj", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(subName, "bin", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(subName, "Library", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(subName, "Temp", StringComparison.OrdinalIgnoreCase))
                            continue;
                        stack.Push(subdirs[i]);
                    }
                }
            }

            public string GetTypeGuard(Type t)
            {
                if (t == null || t.IsGenericParameter) return null;
                if (t.IsArray || t.IsByRef || t.IsPointer) return GetTypeGuard(t.GetElementType());
                string guard = null;
                if (t.IsGenericType && !t.IsGenericTypeDefinition)
                {
                    guard = AndGuard(guard, GetTypeGuard(t.GetGenericTypeDefinition()));
                    var args = t.GetGenericArguments();
                    for (int i = 0; i < args.Length; ++i)
                        guard = AndGuard(guard, GetTypeGuard(args[i]));
                }
                string asm = t.Assembly != null ? t.Assembly.GetName().Name : null;
                if (!string.IsNullOrEmpty(asm))
                {
                    if (string.Equals(asm, "UnityEditor", StringComparison.Ordinal) ||
                        asm.StartsWith("UnityEditor.", StringComparison.Ordinal) ||
                        string.Equals(asm, "Assembly-CSharp-Editor", StringComparison.Ordinal) ||
                        string.Equals(asm, "Assembly-CSharp-Editor-firstpass", StringComparison.Ordinal) ||
                        asm.EndsWith(".Editor", StringComparison.Ordinal) ||
                        asm.EndsWith("-Editor", StringComparison.Ordinal))
                        return "UNITY_EDITOR";
                }
                string full = t.IsGenericType ? t.GetGenericTypeDefinition().FullName : t.FullName;
                if (full != null && typeGuards.TryGetValue(full, out string tg))
                    guard = AndGuard(guard, tg);
                if (t.DeclaringType != null)
                    guard = AndGuard(guard, GetTypeGuard(t.DeclaringType));
                return guard;
            }

            static string NormalizeClrType(Type t, bool stripNullable)
            {
                if (t == null) return "";
                if (t.IsByRef) return NormalizeClrType(t.GetElementType(), stripNullable) + "&";
                if (t.IsPointer) return NormalizeClrType(t.GetElementType(), stripNullable) + "*";
                if (t.IsArray) return NormalizeClrType(t.GetElementType(), stripNullable) + "[" + new string(',', t.GetArrayRank() - 1) + "]";
                if (t.IsGenericType)
                {
                    var def = t.GetGenericTypeDefinition();
                    if (def == typeof(Nullable<>))
                    {
                        string inner = NormalizeClrType(t.GetGenericArguments()[0], stripNullable);
                        return stripNullable ? inner : inner + "?";
                    }
                    string simple = def.Name;
                    int tick = simple.IndexOf('`');
                    if (tick >= 0) simple = simple.Substring(0, tick);
                    var gargs = t.GetGenericArguments();
                    var parts = new string[gargs.Length];
                    for (int i = 0; i < gargs.Length; ++i)
                        parts[i] = NormalizeClrType(gargs[i], stripNullable);
                    return simple + "<" + string.Join(",", parts) + ">";
                }
                return t.Name;
            }

            static string FormatClrParams(ParameterInfo[] ps, bool stripNullable)
            {
                if (ps == null || ps.Length == 0) return "";
                var parts = new string[ps.Length];
                for (int i = 0; i < ps.Length; ++i)
                    parts[i] = NormalizeClrType(ps[i].ParameterType, stripNullable);
                return string.Join(",", parts);
            }

            public string GetMemberGuard(MemberInfo member)
            {
                if (member == null) return null;
                string guard = null;
                try
                {
                    var attrs = member.GetCustomAttributes(typeof(System.Diagnostics.ConditionalAttribute), true);
                    for (int i = 0; i < attrs.Length; ++i)
                    {
                        if (attrs[i] is System.Diagnostics.ConditionalAttribute ca &&
                            IsEditorOnlySymbol(ca.ConditionString))
                            return ca.ConditionString;
                    }
                }
                catch { }
                var decl = member.DeclaringType;
                if (decl == null) return guard;
                guard = AndGuard(guard, GetTypeGuard(decl));
                string declFull = decl.IsGenericType ? decl.GetGenericTypeDefinition().FullName : decl.FullName;
                if (declFull == null) return guard;

                if (member is MethodBase mb)
                {
                    var ps = mb.GetParameters();
                    string exactKey = declFull + "::" + mb.Name + "(" + FormatClrParams(ps, false) + ")";
                    if (memberGuards.TryGetValue(exactKey, out string emg))
                        return AndGuard(guard, emg);
                    if (mb.IsSpecialName &&
                        (mb.Name.StartsWith("get_", StringComparison.Ordinal) ||
                         mb.Name.StartsWith("set_", StringComparison.Ordinal) ||
                         mb.Name.StartsWith("add_", StringComparison.Ordinal) ||
                         mb.Name.StartsWith("remove_", StringComparison.Ordinal)))
                    {
                        if (memberGuards.TryGetValue(declFull + "::" + mb.Name, out string smg))
                            return AndGuard(guard, smg);
                        return guard;
                    }
                    string noQKey = declFull + "::" + mb.Name + "~(" + FormatClrParams(ps, true) + ")";
                    if (memberGuards.TryGetValue(noQKey, out string nqmg))
                        return AndGuard(guard, nqmg);
                    string arityKey = declFull + "::" + mb.Name + "#" + ps.Length;
                    if (memberGuards.TryGetValue(arityKey, out string amg))
                        return AndGuard(guard, amg);
                    return guard;
                }

                if (memberGuards.TryGetValue(declFull + "::" + member.Name, out string mg))
                    guard = AndGuard(guard, mg);
                return guard;
            }

            // --- Preprocessor boolean AST & exact small-SAT evaluator ---
            abstract class PpExpr
            {
                public abstract void CollectSymbols(HashSet<string> syms);
                public abstract bool Eval(Dictionary<string, bool> env);
                public abstract string ToCode(bool topLevel = false);
            }
            sealed class PpBool : PpExpr
            {
                readonly bool val;
                public PpBool(bool v) { val = v; }
                public override void CollectSymbols(HashSet<string> syms) {}
                public override bool Eval(Dictionary<string, bool> env) => val;
                public override string ToCode(bool topLevel = false) => val ? "true" : "false";
            }
            sealed class PpSym : PpExpr
            {
                readonly string name;
                public PpSym(string n) { name = n; }
                public override void CollectSymbols(HashSet<string> syms) => syms.Add(name);
                public override bool Eval(Dictionary<string, bool> env) => env.TryGetValue(name, out bool v) && v;
                public override string ToCode(bool topLevel = false) => name;
            }
            sealed class PpNot : PpExpr
            {
                internal readonly PpExpr Inner;
                public PpNot(PpExpr e) { Inner = e; }
                public override void CollectSymbols(HashSet<string> syms) => Inner.CollectSymbols(syms);
                public override bool Eval(Dictionary<string, bool> env) => !Inner.Eval(env);
                public override string ToCode(bool topLevel = false)
                {
                    if (Inner is PpNot doubleNot) return doubleNot.Inner.ToCode(topLevel);
                    return "!" + Inner.ToCode(false);
                }
            }
            sealed class PpBin : PpExpr
            {
                readonly string op;
                readonly PpExpr left, right;
                public PpBin(string o, PpExpr l, PpExpr r) { op = o; left = l; right = r; }
                public override void CollectSymbols(HashSet<string> syms) { left.CollectSymbols(syms); right.CollectSymbols(syms); }
                public override bool Eval(Dictionary<string, bool> env)
                {
                    switch (op)
                    {
                        case "&&": return left.Eval(env) && right.Eval(env);
                        case "||": return left.Eval(env) || right.Eval(env);
                        case "==": return left.Eval(env) == right.Eval(env);
                        case "!=": return left.Eval(env) != right.Eval(env);
                        default: return true;
                    }
                }
                public override string ToCode(bool topLevel = false)
                {
                    string expr = left.ToCode(false) + " " + op + " " + right.ToCode(false);
                    return topLevel ? expr : "(" + expr + ")";
                }
            }

            static PpExpr ParsePpExpr(string raw)
            {
                if (string.IsNullOrWhiteSpace(raw)) return null;
                var toks = new List<string>();
                int i = 0, n = raw.Length;
                while (i < n)
                {
                    char c = raw[i];
                    if (char.IsWhiteSpace(c)) { ++i; continue; }
                    if (c == '/' && i + 1 < n && raw[i + 1] == '/') break;
                    if (c == '/' && i + 1 < n && raw[i + 1] == '*')
                    {
                        int end = raw.IndexOf("*/", i + 2, StringComparison.Ordinal);
                        if (end < 0) break;
                        i = end + 2;
                        continue;
                    }
                    if (i + 1 < n && ((c == '&' && raw[i + 1] == '&') || (c == '|' && raw[i + 1] == '|') ||
                        (c == '=' && raw[i + 1] == '=') || (c == '!' && raw[i + 1] == '=')))
                    {
                        toks.Add(raw.Substring(i, 2));
                        i += 2;
                        continue;
                    }
                    if (c == '!' || c == '(' || c == ')')
                    {
                        toks.Add(c.ToString());
                        ++i;
                        continue;
                    }
                    if (char.IsLetter(c) || c == '_')
                    {
                        int start = i;
                        while (i < n && (char.IsLetterOrDigit(raw[i]) || raw[i] == '_')) ++i;
                        toks.Add(raw.Substring(start, i - start));
                        continue;
                    }
                    return null;
                }
                int pos = 0;
                PpExpr ParseOr()
                {
                    var left = ParseAnd();
                    if (left == null) return null;
                    while (pos < toks.Count && toks[pos] == "||") { ++pos; var r = ParseAnd(); if (r == null) return null; left = new PpBin("||", left, r); }
                    return left;
                }
                PpExpr ParseAnd()
                {
                    var left = ParseEq();
                    if (left == null) return null;
                    while (pos < toks.Count && toks[pos] == "&&") { ++pos; var r = ParseEq(); if (r == null) return null; left = new PpBin("&&", left, r); }
                    return left;
                }
                PpExpr ParseEq()
                {
                    var left = ParseUnary();
                    if (left == null) return null;
                    while (pos < toks.Count && (toks[pos] == "==" || toks[pos] == "!=")) { string op = toks[pos++]; var r = ParseUnary(); if (r == null) return null; left = new PpBin(op, left, r); }
                    return left;
                }
                PpExpr ParseUnary()
                {
                    if (pos >= toks.Count) return null;
                    if (toks[pos] == "!") { ++pos; var inner = ParseUnary(); return inner == null ? null : new PpNot(inner); }
                    if (toks[pos] == "(")
                    {
                        ++pos;
                        var inner = ParseOr();
                        if (inner == null || pos >= toks.Count || toks[pos] != ")") return null;
                        ++pos;
                        return inner;
                    }
                    string tok = toks[pos++];
                    if (tok == "true") return new PpBool(true);
                    if (tok == "false") return new PpBool(false);
                    if (tok == ")" || tok == "&&" || tok == "||" || tok == "==" || tok == "!=") return null;
                    return new PpSym(tok);
                }
                var expr = ParseOr();
                return pos == toks.Count ? expr : null;
            }

            sealed class PpFrame
            {
                public readonly List<PpExpr> Prior = new List<PpExpr>();
                public PpExpr Current; // null for #else or unparseable
                public bool CurrentUnknown;
                public bool CurrentEditorOnly;
                public List<Scope> SavedScopes;
                public List<Scope> BestEndScopes;
                public bool HasNonEditorBranch;
                public string SavedFileNs;
                public string BestFileNs;
            }

            static string FormatConds(List<PpExpr> conds)
            {
                if (conds.Count == 1) return conds[0].ToCode(true);
                var parts = new string[conds.Count];
                for (int c = 0; c < conds.Count; ++c) parts[c] = conds[c].ToCode(false);
                return string.Join(" && ", parts);
            }

            static string ComputeStackGuard(List<PpFrame> stack)
            {
                if (stack.Count == 0) return null;
                var conds = new List<PpExpr>();
                var syms = new HashSet<string>(StringComparer.Ordinal);
                for (int i = 0; i < stack.Count; ++i)
                {
                    var f = stack[i];
                    if (f.CurrentUnknown) continue;
                    for (int j = 0; j < f.Prior.Count; ++j)
                    {
                        if (f.Prior[j] == null) continue;
                        var neg = new PpNot(f.Prior[j]);
                        neg.CollectSymbols(syms);
                        conds.Add(neg);
                    }
                    if (f.Current != null)
                    {
                        f.Current.CollectSymbols(syms);
                        conds.Add(f.Current);
                    }
                }
                if (conds.Count == 0) return null;
                var editorSyms = new List<string>();
                var otherList = new List<string>();
                foreach (var s in syms)
                {
                    if (IsEditorOnlySymbol(s)) editorSyms.Add(s);
                    else otherList.Add(s);
                }
                if (editorSyms.Count == 0) return null;
                if (otherList.Count > 8) return null;
                var others = otherList.ToArray();
                var env = new Dictionary<string, bool>(StringComparer.Ordinal);
                for (int e = 0; e < editorSyms.Count; ++e) env[editorSyms[e]] = false;
                int combos = 1 << others.Length;
                bool anyTrue = false;
                bool anyFalse = false;
                for (int mask = 0; mask < combos; ++mask)
                {
                    for (int b = 0; b < others.Length; ++b)
                        env[others[b]] = ((mask >> b) & 1) != 0;
                    bool allTrue = true;
                    for (int c = 0; c < conds.Count; ++c)
                    {
                        if (!conds[c].Eval(env)) { allTrue = false; break; }
                    }
                    if (allTrue) anyTrue = true; else anyFalse = true;
                }
                if (!anyFalse) return null;
                if (!anyTrue && others.Length == 0 && editorSyms.Count == 1 &&
                    string.Equals(editorSyms[0], "UNITY_EDITOR", StringComparison.Ordinal))
                    return "UNITY_EDITOR";
                // Preserve exact expression for editor-platform guards (UNITY_EDITOR_WIN/OSX/LINUX)
                // and mixed guards (UNITY_EDITOR || DEVELOPMENT_BUILD).
                return FormatConds(conds);
            }

            enum ScopeKind { Namespace, Type, CodeBlock }
            struct Scope
            {
                public ScopeKind Kind;
                public string FullName;
                public string SimpleName;
            }

            static string CombineNs(string ns, string name) =>
                string.IsNullOrEmpty(ns) ? name : ns + "." + name;

            static string CurrentNamespace(List<Scope> scopes, string fileNs)
            {
                string ns = fileNs ?? "";
                for (int i = 0; i < scopes.Count; ++i)
                    if (scopes[i].Kind == ScopeKind.Namespace)
                        ns = CombineNs(ns, scopes[i].FullName);
                return ns;
            }

            static void ScanFile(string text,
                Dictionary<string, string> rawTypes,
                Dictionary<string, string> guardedPartialTypes,
                Dictionary<string, string> partialTypes,
                Dictionary<string, string> rawMembers)
            {
                var scopes = new List<Scope>();
                var ppStack = new List<PpFrame>();
                var typeAliases = new Dictionary<string, string>(StringComparer.Ordinal);
                string fileNs = "";
                bool inBlockComment = false;
                bool inVerbatimString = false;
                var stmt = new List<string>();
                var parenTokens = new Dictionary<int, List<string>>();
                List<string> activeParenTokens = null;
                int parenDepth = 0;
                int bracketDepth = 0;
                bool skipUntilSemi = false;
                int skipScopeDepth = 0;
                string curGuard = null;

                void ResetStmt()
                {
                    stmt.Clear();
                    parenTokens.Clear();
                    activeParenTokens = null;
                }

                void FlushBranchResult(PpFrame top)
                {
                    if (!top.HasNonEditorBranch || !top.CurrentEditorOnly)
                    {
                        if (!top.CurrentEditorOnly)
                        {
                            top.HasNonEditorBranch = true;
                            top.BestEndScopes = new List<Scope>(scopes);
                            top.BestFileNs = fileNs;
                        }
                        else if (top.BestEndScopes == null)
                        {
                            top.BestEndScopes = new List<Scope>(scopes);
                            top.BestFileNs = fileNs;
                        }
                    }
                }

                void HandleDeclaration(char terminator)
                {
                    if (stmt.Count == 0)
                    {
                        if (terminator == '{') scopes.Add(new Scope { Kind = ScopeKind.CodeBlock });
                        return;
                    }
                    ScopeKind parentKind = scopes.Count == 0 ? ScopeKind.Namespace : scopes[scopes.Count - 1].Kind;
                    if (parentKind == ScopeKind.CodeBlock)
                    {
                        ResetStmt();
                        if (terminator == '{') scopes.Add(new Scope { Kind = ScopeKind.CodeBlock });
                        return;
                    }

                    // 0. File/namespace using alias directive: using Alias = TargetType;
                    if (parentKind == ScopeKind.Namespace && terminator == ';' &&
                        stmt.Count >= 4 && stmt[0] == "using" && IsIdent(stmt[1]) && stmt[2] == "=")
                    {
                        string alias = stmt[1];
                        string targetNorm = NormalizeSourceTypeTokens(stmt, 3, stmt.Count, typeAliases, false);
                        if (!string.IsNullOrEmpty(targetNorm))
                            typeAliases[alias] = targetNorm;
                        ResetStmt();
                        return;
                    }

                    // 1. Namespace declaration
                    if (parentKind == ScopeKind.Namespace && stmt[0] == "namespace")
                    {
                        var sb = new System.Text.StringBuilder();
                        for (int k = 1; k < stmt.Count; ++k)
                        {
                            if (stmt[k] == "." || IsIdent(stmt[k])) sb.Append(stmt[k]);
                        }
                        string nsName = sb.ToString();
                        ResetStmt();
                        if (terminator == ';')
                        {
                            fileNs = CombineNs(fileNs, nsName);
                        }
                        else if (terminator == '{')
                        {
                            scopes.Add(new Scope { Kind = ScopeKind.Namespace, FullName = nsName, SimpleName = nsName });
                        }
                        return;
                    }

                    // 2. Type declaration (top-level or nested)
                    int typeKwIdx = FindTopLevelTypeKeyword(stmt);
                    if (typeKwIdx >= 0)
                    {
                        int nameIdx = typeKwIdx + 1;
                        if (stmt[typeKwIdx] == "record" && nameIdx < stmt.Count &&
                            (stmt[nameIdx] == "class" || stmt[nameIdx] == "struct"))
                            ++nameIdx;
                        if (nameIdx < stmt.Count && IsIdent(stmt[nameIdx]))
                        {
                            string simple = stmt[nameIdx];
                            int arity = CountGenericArity(stmt, nameIdx + 1);
                            string clrSimple = arity > 0 ? simple + "`" + arity : simple;
                            string fullName;
                            if (parentKind == ScopeKind.Type)
                                fullName = scopes[scopes.Count - 1].FullName + "+" + clrSimple;
                            else
                                fullName = CombineNs(CurrentNamespace(scopes, fileNs), clrSimple);
                            bool isPartial = false;
                            for (int k = 0; k < typeKwIdx; ++k)
                                if (stmt[k] == "partial") { isPartial = true; break; }
                            RecordGuard(rawTypes, fullName, curGuard);
                            if (isPartial && !partialTypes.ContainsKey(fullName))
                                partialTypes[fullName] = simple;
                            if (!string.IsNullOrEmpty(curGuard) && isPartial && !guardedPartialTypes.ContainsKey(fullName))
                                guardedPartialTypes[fullName] = simple;
                            ResetStmt();
                            if (terminator == '{')
                                scopes.Add(new Scope { Kind = ScopeKind.Type, FullName = fullName, SimpleName = simple });
                            return;
                        }
                    }

                    // 3. Member declaration inside a Type
                    if (parentKind == ScopeKind.Type)
                    {
                        string ownerFull = scopes[scopes.Count - 1].FullName;
                        string ownerSimple = scopes[scopes.Count - 1].SimpleName;
                        ExtractMembers(stmt, parenTokens, typeAliases, terminator, ownerFull, ownerSimple, rawMembers, curGuard);
                    }

                    ResetStmt();
                    if (terminator == '{')
                        scopes.Add(new Scope { Kind = ScopeKind.CodeBlock });
                }

                int len = text.Length;
                int lineStart = 0;
                while (lineStart < len)
                {
                    int lineEnd = text.IndexOf('\n', lineStart);
                    if (lineEnd < 0) lineEnd = len;
                    int rawEnd = lineEnd > lineStart && text[lineEnd - 1] == '\r' ? lineEnd - 1 : lineEnd;

                    // Check preprocessor directive on this line (outside block comments & verbatim strings)
                    if (!inBlockComment && !inVerbatimString)
                    {
                        int p = lineStart;
                        while (p < rawEnd && (text[p] == ' ' || text[p] == '\t')) ++p;
                        if (p < rawEnd && text[p] == '#')
                        {
                            ++p;
                            while (p < rawEnd && (text[p] == ' ' || text[p] == '\t')) ++p;
                            int kwStart = p;
                            while (p < rawEnd && char.IsLetter(text[p])) ++p;
                            string kw = text.Substring(kwStart, p - kwStart);
                            string rest = p < rawEnd ? text.Substring(p, rawEnd - p) : "";
                            if (kw == "if")
                            {
                                var expr = ParsePpExpr(rest);
                                var frame = new PpFrame {
                                    Current = expr,
                                    CurrentUnknown = expr == null,
                                    SavedScopes = new List<Scope>(scopes),
                                    SavedFileNs = fileNs,
                                };
                                ppStack.Add(frame);
                                curGuard = ComputeStackGuard(ppStack);
                                frame.CurrentEditorOnly = !string.IsNullOrEmpty(curGuard);
                                ResetStmt(); parenDepth = 0; bracketDepth = 0; skipUntilSemi = false;
                            }
                            else if (kw == "elif" && ppStack.Count > 0)
                            {
                                var top = ppStack[ppStack.Count - 1];
                                FlushBranchResult(top);
                                if (top.Current != null) top.Prior.Add(top.Current);
                                var expr = ParsePpExpr(rest);
                                top.Current = expr;
                                top.CurrentUnknown = expr == null;
                                scopes = new List<Scope>(top.SavedScopes);
                                fileNs = top.SavedFileNs;
                                curGuard = ComputeStackGuard(ppStack);
                                top.CurrentEditorOnly = !string.IsNullOrEmpty(curGuard);
                                ResetStmt(); parenDepth = 0; bracketDepth = 0; skipUntilSemi = false;
                            }
                            else if (kw == "else" && ppStack.Count > 0)
                            {
                                var top = ppStack[ppStack.Count - 1];
                                FlushBranchResult(top);
                                if (top.Current != null) top.Prior.Add(top.Current);
                                top.Current = null;
                                top.CurrentUnknown = false;
                                scopes = new List<Scope>(top.SavedScopes);
                                fileNs = top.SavedFileNs;
                                curGuard = ComputeStackGuard(ppStack);
                                top.CurrentEditorOnly = !string.IsNullOrEmpty(curGuard);
                                ResetStmt(); parenDepth = 0; bracketDepth = 0; skipUntilSemi = false;
                            }
                            else if (kw == "endif" && ppStack.Count > 0)
                            {
                                var top = ppStack[ppStack.Count - 1];
                                FlushBranchResult(top);
                                ppStack.RemoveAt(ppStack.Count - 1);
                                if (top.BestEndScopes != null)
                                {
                                    scopes = top.BestEndScopes;
                                    fileNs = top.BestFileNs;
                                }
                                curGuard = ComputeStackGuard(ppStack);
                                ResetStmt(); parenDepth = 0; bracketDepth = 0; skipUntilSemi = false;
                            }
                            lineStart = lineEnd + 1;
                            continue;
                        }
                    }

                    // Tokenize line
                    int i = lineStart;
                    while (i < rawEnd)
                    {
                        if (inBlockComment)
                        {
                            int end = text.IndexOf("*/", i, rawEnd - i, StringComparison.Ordinal);
                            if (end < 0) { i = rawEnd; break; }
                            inBlockComment = false;
                            i = end + 2;
                            continue;
                        }
                        if (inVerbatimString)
                        {
                            while (i < rawEnd)
                            {
                                if (text[i] == '"')
                                {
                                    if (i + 1 < rawEnd && text[i + 1] == '"') { i += 2; continue; }
                                    inVerbatimString = false;
                                    ++i;
                                    break;
                                }
                                ++i;
                            }
                            continue;
                        }

                        char c = text[i];
                        if (char.IsWhiteSpace(c)) { ++i; continue; }
                        if (c == '/' && i + 1 < rawEnd && text[i + 1] == '/') break;
                        if (c == '/' && i + 1 < rawEnd && text[i + 1] == '*') { inBlockComment = true; i += 2; continue; }
                        if (c == '@' && i + 1 < rawEnd && text[i + 1] == '"') { inVerbatimString = true; i += 2; continue; }
                        if ((c == '$' && i + 2 < rawEnd && text[i + 1] == '@' && text[i + 2] == '"') ||
                            (c == '@' && i + 2 < rawEnd && text[i + 1] == '$' && text[i + 2] == '"'))
                        { inVerbatimString = true; i += 3; continue; }
                        if (c == '$' && i + 1 < rawEnd && text[i + 1] == '"') { ++i; c = '"'; }
                        if (c == '"')
                        {
                            ++i;
                            while (i < rawEnd)
                            {
                                if (text[i] == '\\') { i += 2; continue; }
                                if (text[i] == '"') { ++i; break; }
                                ++i;
                            }
                            continue;
                        }
                        if (c == '\'')
                        {
                            ++i;
                            while (i < rawEnd)
                            {
                                if (text[i] == '\\') { i += 2; continue; }
                                if (text[i] == '\'') { ++i; break; }
                                ++i;
                            }
                            continue;
                        }

                        // Skip inside expression-bodied member until terminating ';'
                        if (skipUntilSemi)
                        {
                            if (c == '{') scopes.Add(new Scope { Kind = ScopeKind.CodeBlock });
                            else if (c == '}')
                            {
                                if (scopes.Count > 0) scopes.RemoveAt(scopes.Count - 1);
                                if (scopes.Count < skipScopeDepth) skipUntilSemi = false;
                            }
                            else if (c == '(') ++parenDepth;
                            else if (c == ')') { if (parenDepth > 0) --parenDepth; }
                            else if (c == '[') ++bracketDepth;
                            else if (c == ']') { if (bracketDepth > 0) --bracketDepth; }
                            else if (c == ';' && parenDepth == 0 && bracketDepth == 0 && scopes.Count == skipScopeDepth)
                                skipUntilSemi = false;
                            ++i;
                            continue;
                        }

                        if (c == '{')
                        {
                            if (parenDepth == 0 && bracketDepth == 0)
                                HandleDeclaration('{');
                            else
                                scopes.Add(new Scope { Kind = ScopeKind.CodeBlock });
                            ++i;
                            continue;
                        }
                        if (c == '}')
                        {
                            ResetStmt();
                            if (scopes.Count > 0) scopes.RemoveAt(scopes.Count - 1);
                            ++i;
                            continue;
                        }
                        if (c == ';')
                        {
                            if (parenDepth == 0 && bracketDepth == 0)
                                HandleDeclaration(';');
                            ++i;
                            continue;
                        }
                        if (c == '=' && i + 1 < rawEnd && text[i + 1] == '>')
                        {
                            if (parenDepth == 0 && bracketDepth == 0)
                            {
                                bool inType = scopes.Count > 0 && scopes[scopes.Count - 1].Kind == ScopeKind.Type;
                                if (inType)
                                {
                                    HandleDeclaration('>');
                                    skipUntilSemi = true;
                                    skipScopeDepth = scopes.Count;
                                }
                                else ResetStmt();
                            }
                            i += 2;
                            continue;
                        }

                        bool collect = scopes.Count == 0 || scopes[scopes.Count - 1].Kind != ScopeKind.CodeBlock;
                        if (c == '[')
                        {
                            if (activeParenTokens != null) activeParenTokens.Add("[");
                            else if (collect && bracketDepth == 0 && parenDepth == 0 && stmt.Count > 0) stmt.Add("[");
                            ++bracketDepth;
                            ++i;
                            continue;
                        }
                        if (c == ']')
                        {
                            if (bracketDepth > 0) --bracketDepth;
                            if (activeParenTokens != null) activeParenTokens.Add("]");
                            else if (collect && bracketDepth == 0 && parenDepth == 0 && stmt.Count > 0 && stmt[stmt.Count - 1] == "[") stmt.Add("]");
                            ++i;
                            continue;
                        }
                        if (c == '(')
                        {
                            if (collect && bracketDepth == 0 && parenDepth == 0)
                            {
                                int pIdx = stmt.Count;
                                stmt.Add("(");
                                if (scopes.Count > 0 && scopes[scopes.Count - 1].Kind == ScopeKind.Type)
                                {
                                    activeParenTokens = new List<string>();
                                    parenTokens[pIdx] = activeParenTokens;
                                }
                            }
                            else if (activeParenTokens != null)
                            {
                                activeParenTokens.Add("(");
                            }
                            ++parenDepth;
                            ++i;
                            continue;
                        }
                        if (c == ')')
                        {
                            if (parenDepth > 0) --parenDepth;
                            if (parenDepth == 0)
                            {
                                activeParenTokens = null;
                                if (collect && bracketDepth == 0) stmt.Add(")");
                            }
                            else if (activeParenTokens != null)
                            {
                                activeParenTokens.Add(")");
                            }
                            ++i;
                            continue;
                        }

                        if (c == '@' && i + 1 < rawEnd && (char.IsLetter(text[i + 1]) || text[i + 1] == '_'))
                        {
                            ++i;
                            int s = i;
                            while (i < rawEnd && (char.IsLetterOrDigit(text[i]) || text[i] == '_')) ++i;
                            string id = text.Substring(s, i - s);
                            if (activeParenTokens != null) activeParenTokens.Add(id);
                            else if (collect && parenDepth == 0 && bracketDepth == 0) stmt.Add(id);
                            continue;
                        }
                        if (char.IsLetter(c) || c == '_')
                        {
                            int s = i;
                            while (i < rawEnd && (char.IsLetterOrDigit(text[i]) || text[i] == '_')) ++i;
                            string id = text.Substring(s, i - s);
                            if (activeParenTokens != null) activeParenTokens.Add(id);
                            else if (collect && parenDepth == 0 && bracketDepth == 0) stmt.Add(id);
                            continue;
                        }
                        if (c == '<' || c == '>' || c == ',' || c == '=' || c == ':' || c == '.' || c == '?' || c == '*')
                        {
                            if (activeParenTokens != null) activeParenTokens.Add(c.ToString());
                            else if (collect && parenDepth == 0 && bracketDepth == 0 && c != '*') stmt.Add(c.ToString());
                        }
                        ++i;
                    }
                    lineStart = lineEnd + 1;
                }
            }

            static bool IsIdent(string s)
            {
                if (string.IsNullOrEmpty(s)) return false;
                char c0 = s[0];
                if (!char.IsLetter(c0) && c0 != '_') return false;
                for (int i = 1; i < s.Length; ++i)
                    if (!char.IsLetterOrDigit(s[i]) && s[i] != '_') return false;
                return true;
            }

            static int FindTopLevelTypeKeyword(List<string> stmt)
            {
                int angle = 0;
                for (int i = 0; i < stmt.Count; ++i)
                {
                    string t = stmt[i];
                    if (t == "<") { ++angle; continue; }
                    if (t == ">") { if (angle > 0) --angle; continue; }
                    if (angle > 0) continue;
                    if (t == ":" || t == "=" || t == "(" || t == "where") return -1;
                    if (TypeKeywords.Contains(t)) return i;
                }
                return -1;
            }

            static int CountGenericArity(List<string> stmt, int startIdx)
            {
                if (startIdx >= stmt.Count || stmt[startIdx] != "<") return 0;
                int depth = 0, commas = 0;
                for (int i = startIdx; i < stmt.Count; ++i)
                {
                    if (stmt[i] == "<") ++depth;
                    else if (stmt[i] == ">") { --depth; if (depth == 0) return commas + 1; }
                    else if (stmt[i] == "," && depth == 1) ++commas;
                }
                return 0;
            }

            static void RecordMember(Dictionary<string, string> target, string ownerFull, string name, bool includeAccessors, string guard)
            {
                if (string.IsNullOrEmpty(name) || Modifiers.Contains(name)) return;
                RecordGuard(target, ownerFull + "::" + name, guard);
                if (includeAccessors)
                {
                    RecordGuard(target, ownerFull + "::get_" + name, guard);
                    RecordGuard(target, ownerFull + "::set_" + name, guard);
                    RecordGuard(target, ownerFull + "::add_" + name, guard);
                    RecordGuard(target, ownerFull + "::remove_" + name, guard);
                }
            }

            static string NormalizeSourceTypeTokens(List<string> toks, int start, int end,
                Dictionary<string, string> aliases, bool stripNullable)
            {
                if (start >= end) return "";
                // Strip trailing array/pointer/nullable suffixes outside angle/paren depth
                var suffixes = new List<string>();
                while (end > start)
                {
                    string last = toks[end - 1];
                    if (last == "?")
                    {
                        if (!stripNullable) suffixes.Add("?");
                        --end;
                        continue;
                    }
                    if (last == "*")
                    {
                        suffixes.Add("*");
                        --end;
                        continue;
                    }
                    if (last == "]")
                    {
                        int b = end - 2;
                        int commas = 0;
                        bool ok = true;
                        while (b >= start && toks[b] != "[")
                        {
                            if (toks[b] == ",") ++commas;
                            else { ok = false; break; }
                            --b;
                        }
                        if (ok && b >= start && toks[b] == "[")
                        {
                            suffixes.Add("[" + new string(',', commas) + "]");
                            end = b;
                            continue;
                        }
                    }
                    break;
                }
                suffixes.Reverse();
                string suffixStr = string.Concat(suffixes);
                if (start >= end) return suffixStr;

                // Tuple type: (T1 a, T2 b) -> ValueTuple<T1,T2>
                if (toks[start] == "(" && toks[end - 1] == ")")
                {
                    var items = new List<string>();
                    int segStart = start + 1, a = 0, p = 0, br = 0;
                    for (int i = start + 1; i <= end - 1; ++i)
                    {
                        bool atEnd = i == end - 1;
                        if (!atEnd)
                        {
                            string tk = toks[i];
                            if (tk == "<") { ++a; continue; }
                            if (tk == ">") { if (a > 0) --a; continue; }
                            if (tk == "(") { ++p; continue; }
                            if (tk == ")") { if (p > 0) --p; continue; }
                            if (tk == "[") { ++br; continue; }
                            if (tk == "]") { if (br > 0) --br; continue; }
                        }
                        if (atEnd || (a == 0 && p == 0 && br == 0 && toks[i] == ","))
                        {
                            int segEnd = i;
                            if (segEnd - segStart >= 2 && IsIdent(toks[segEnd - 1]) &&
                                toks[segEnd - 2] != "." && toks[segEnd - 2] != ":")
                                --segEnd;
                            if (segEnd > segStart)
                                items.Add(NormalizeSourceTypeTokens(toks, segStart, segEnd, aliases, stripNullable));
                            segStart = i + 1;
                        }
                    }
                    return "ValueTuple<" + string.Join(",", items) + ">" + suffixStr;
                }

                // Generic arguments at end: Foo.Bar<A, B>
                int genOpen = -1;
                if (toks[end - 1] == ">")
                {
                    int d = 0;
                    for (int i = end - 1; i >= start; --i)
                    {
                        if (toks[i] == ">") ++d;
                        else if (toks[i] == "<") { --d; if (d == 0) { genOpen = i; break; } }
                    }
                }
                int nameEnd = genOpen >= 0 ? genOpen : end;
                string simpleName = "";
                for (int i = nameEnd - 1; i >= start; --i)
                {
                    if (IsIdent(toks[i])) { simpleName = toks[i]; break; }
                }
                if (string.IsNullOrEmpty(simpleName)) return suffixStr;
                if (genOpen < 0)
                {
                    if (BuiltinTypeMap.TryGetValue(simpleName, out string mapped))
                        simpleName = mapped;
                    else if (aliases != null && nameEnd - start == 1 && aliases.TryGetValue(simpleName, out string aliased))
                        simpleName = stripNullable ? aliased.Replace("?", "") : aliased;
                    return simpleName + suffixStr;
                }

                var gArgs = new List<string>();
                int gStart = genOpen + 1, ga = 0, gp = 0, gbr = 0;
                for (int i = genOpen + 1; i <= end - 1; ++i)
                {
                    bool atEnd = i == end - 1;
                    if (!atEnd)
                    {
                        string tk = toks[i];
                        if (tk == "<") { ++ga; continue; }
                        if (tk == ">") { if (ga > 0) --ga; continue; }
                        if (tk == "(") { ++gp; continue; }
                        if (tk == ")") { if (gp > 0) --gp; continue; }
                        if (tk == "[") { ++gbr; continue; }
                        if (tk == "]") { if (gbr > 0) --gbr; continue; }
                    }
                    if (atEnd || (ga == 0 && gp == 0 && gbr == 0 && toks[i] == ","))
                    {
                        if (i > gStart)
                            gArgs.Add(NormalizeSourceTypeTokens(toks, gStart, i, aliases, stripNullable));
                        gStart = i + 1;
                    }
                }
                if (string.Equals(simpleName, "Nullable", StringComparison.Ordinal) && gArgs.Count == 1)
                    return (stripNullable ? gArgs[0] : gArgs[0] + "?") + suffixStr;
                return simpleName + "<" + string.Join(",", gArgs) + ">" + suffixStr;
            }

            static void ParseParamSignatures(List<string> ptoks, Dictionary<string, string> aliases,
                out string exactSig, out string noQSig, out int paramCount)
            {
                if (ptoks == null || ptoks.Count == 0)
                {
                    exactSig = "";
                    noQSig = "";
                    paramCount = 0;
                    return;
                }
                var exactParts = new List<string>();
                var noQParts = new List<string>();
                int segStart = 0, a = 0, p = 0, br = 0;
                for (int i = 0; i <= ptoks.Count; ++i)
                {
                    bool atEnd = i == ptoks.Count;
                    if (!atEnd)
                    {
                        string tk = ptoks[i];
                        if (tk == "<") { ++a; continue; }
                        if (tk == ">") { if (a > 0) --a; continue; }
                        if (tk == "(") { ++p; continue; }
                        if (tk == ")") { if (p > 0) --p; continue; }
                        if (tk == "[") { ++br; continue; }
                        if (tk == "]") { if (br > 0) --br; continue; }
                    }
                    if (atEnd || (a == 0 && p == 0 && br == 0 && ptoks[i] == ","))
                    {
                        int s = segStart, e = i;
                        // Truncate default value '= ...' at top level
                        int da = 0, dp = 0, dbr = 0;
                        for (int k = s; k < e; ++k)
                        {
                            string tk = ptoks[k];
                            if (tk == "<") ++da;
                            else if (tk == ">") { if (da > 0) --da; }
                            else if (tk == "(") ++dp;
                            else if (tk == ")") { if (dp > 0) --dp; }
                            else if (tk == "[") ++dbr;
                            else if (tk == "]") { if (dbr > 0) --dbr; }
                            else if (da == 0 && dp == 0 && dbr == 0 && tk == "=") { e = k; break; }
                        }
                        // Skip leading parameter attributes [...]
                        while (s < e && ptoks[s] == "[")
                        {
                            int bd = 0, k = s;
                            while (k < e)
                            {
                                if (ptoks[k] == "[") ++bd;
                                else if (ptoks[k] == "]") { --bd; if (bd == 0) { ++k; break; } }
                                ++k;
                            }
                            s = k;
                        }
                        // Skip leading parameter modifiers (this, params, ref, out, in, scoped, readonly)
                        bool isByRef = false;
                        while (s + 2 <= e && ParamModifiers.Contains(ptoks[s]))
                        {
                            string mod = ptoks[s];
                            if (mod == "ref" || mod == "out" || mod == "in") isByRef = true;
                            ++s;
                        }
                        if (s < e)
                        {
                            // Drop trailing parameter name identifier
                            int typeEnd = (e - s >= 2 && IsIdent(ptoks[e - 1])) ? e - 1 : e;
                            string norm = NormalizeSourceTypeTokens(ptoks, s, typeEnd, aliases, false);
                            string normNoQ = NormalizeSourceTypeTokens(ptoks, s, typeEnd, aliases, true);
                            if (isByRef) { norm += "&"; normNoQ += "&"; }
                            exactParts.Add(norm);
                            noQParts.Add(normNoQ);
                        }
                        segStart = i + 1;
                    }
                }
                paramCount = exactParts.Count;
                exactSig = string.Join(",", exactParts);
                noQSig = string.Join(",", noQParts);
            }

            static void RecordCallable(Dictionary<string, string> target, string ownerFull, string name,
                List<string> ptoks, Dictionary<string, string> aliases, string guard)
            {
                if (string.IsNullOrEmpty(name) || Modifiers.Contains(name)) return;
                ParseParamSignatures(ptoks, aliases, out string exactSig, out string noQSig, out int paramCount);
                RecordGuard(target, ownerFull + "::" + name + "(" + exactSig + ")", guard);
                RecordGuard(target, ownerFull + "::" + name + "~(" + noQSig + ")", guard);
                RecordGuard(target, ownerFull + "::" + name + "#" + paramCount, guard);
            }

            static void ExtractMembers(List<string> stmt, Dictionary<int, List<string>> parenTokens,
                Dictionary<string, string> typeAliases, char terminator, string ownerFull, string ownerSimple,
                Dictionary<string, string> target, string guard)
            {
                if (stmt.Count == 0) return;
                bool isEvent = false;
                int start = 0;
                while (start < stmt.Count && Modifiers.Contains(stmt[start]))
                {
                    if (stmt[start] == "event") isEvent = true;
                    ++start;
                }
                if (start >= stmt.Count) return;
                if (stmt[start] == "=" || stmt[start] == "using" || stmt[start] == "delegate") return;

                // Scan for top-level '(' (preceded by identifier or '>') or '=' before anything else
                int parenIdx = -1, eqIdx = -1, angle = 0;
                for (int i = start; i < stmt.Count; ++i)
                {
                    string t = stmt[i];
                    if (t == "<") { ++angle; continue; }
                    if (t == ">") { if (angle > 0) --angle; continue; }
                    if (angle > 0) continue;
                    if (t == "=" && eqIdx < 0) eqIdx = i;
                    if (t == "(" && parenIdx < 0 && i > start && (IsIdent(stmt[i - 1]) || stmt[i - 1] == ">"))
                        parenIdx = i;
                }

                // Case A: Method / Constructor (top-level '(' before any '=')
                if (parenIdx >= 0 && (eqIdx < 0 || parenIdx < eqIdx))
                {
                    int nameIdx = parenIdx - 1;
                    // Skip generic parameter list <T, U> immediately before '('
                    if (nameIdx >= start && stmt[nameIdx] == ">")
                    {
                        int d = 0;
                        while (nameIdx >= start)
                        {
                            if (stmt[nameIdx] == ">") ++d;
                            else if (stmt[nameIdx] == "<") { --d; if (d == 0) { --nameIdx; break; } }
                            --nameIdx;
                        }
                    }
                    if (nameIdx >= start && IsIdent(stmt[nameIdx]))
                    {
                        string mName = stmt[nameIdx];
                        if (mName == "operator") return;
                        parenTokens.TryGetValue(parenIdx, out var ptoks);
                        if (mName == ownerSimple) RecordCallable(target, ownerFull, ".ctor", ptoks, typeAliases, guard);
                        else RecordCallable(target, ownerFull, mName, ptoks, typeAliases, guard);
                    }
                    return;
                }

                // Case B: Property / Event accessor block or expression-bodied property ('{' or '=>' with no '=' before it)
                if ((terminator == '{' || terminator == '>') && eqIdx < 0)
                {
                    for (int i = stmt.Count - 1; i >= start; --i)
                    {
                        if (stmt[i] == "this")
                        {
                            RecordMember(target, ownerFull, "get_Item", false, guard);
                            RecordMember(target, ownerFull, "set_Item", false, guard);
                            return;
                        }
                        if (IsIdent(stmt[i]))
                        {
                            RecordMember(target, ownerFull, stmt[i], true, guard);
                            return;
                        }
                    }
                    return;
                }

                // Case C: Field(s) / field-like event(s) (possibly with '= new T[] { ... }' initializer)
                int segStart = start;
                angle = 0;
                for (int i = start; i <= stmt.Count; ++i)
                {
                    bool atEnd = i == stmt.Count;
                    if (!atEnd)
                    {
                        if (stmt[i] == "<") { ++angle; continue; }
                        if (stmt[i] == ">") { if (angle > 0) --angle; continue; }
                    }
                    if (atEnd || (angle == 0 && stmt[i] == ","))
                    {
                        int segEnd = i;
                        int segEq = -1;
                        int a2 = 0;
                        for (int k = segStart; k < segEnd; ++k)
                        {
                            if (stmt[k] == "<") { ++a2; continue; }
                            if (stmt[k] == ">") { if (a2 > 0) --a2; continue; }
                            if (a2 == 0 && stmt[k] == "=") { segEq = k; break; }
                        }
                        int searchEnd = segEq >= 0 ? segEq : segEnd;
                        for (int k = searchEnd - 1; k >= segStart; --k)
                        {
                            if (IsIdent(stmt[k]))
                            {
                                RecordMember(target, ownerFull, stmt[k], isEvent, guard);
                                break;
                            }
                        }
                        segStart = i + 1;
                    }
                }
            }
        }
    }
}
