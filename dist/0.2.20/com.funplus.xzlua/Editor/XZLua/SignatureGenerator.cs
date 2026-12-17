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

        public static void Write(IEnumerable<Type> types, IEnumerable<Type> structs, string folder,
                                 Func<MethodBase, bool> excluded, Func<MemberInfo, bool> excludedField)
        {
            var values = new HashSet<Type>(structs) {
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
            foreach (var type in types.Distinct().Where(t => Name(t) != null).OrderBy(Name, StringComparer.Ordinal))
            {
                string owner = Name(type);
                int adapters = 0;
                var members = new SortedSet<string>(StringComparer.Ordinal);
                var layouts = new SortedSet<string>(StringComparer.Ordinal);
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
                            directFields.Add($"if ({match}) q.ManagedField<{owner},{value}>(o=>{access},{setter});");
                            layouts.Add($"if ({match}) {{ q.BindField<{value}>(); return; }}");
                            continue;
                        }
                        allNativeLayouts = false;
                        members.Add($"if (q.Field(\"{f.Name}\",{(write?"true":"false")})) {{ if (q.Translator != null) q.Accessor = {bind}; return; }}");
                    }
                }
                if (!type.IsValueType)
                {
                    foreach (var e in type.GetEvents(flags))
                    {
                        if (excludedField(e) || e.GetAddMethod() == null || e.GetAddMethod().IsStatic ||
                            e.IsDefined(typeof(ObsoleteAttribute), false)) continue;
                        // The same generated index validates Player event names
                        // without materializing EventInfo for every owner.
                        if (e.GetRemoveMethod() != null && !e.GetRemoveMethod().IsStatic &&
                            System.Text.RegularExpressions.Regex.IsMatch(e.Name, @"^[a-zA-Z_]\w*$"))
                            layouts.Add($"if (q.Kind == Operation.EventName && q.Name == \"{e.Name}\") {{ q.Found = true; return; }}");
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
                            layouts.Add($"if (q.Kind == Operation.Event && q.A == typeof({argument}))\n" +
                                $"            {{\n                q.Event = BindEvent<O,{argument}>(q.Method);\n                return;\n            }}");
                    }
                }
                if (values.Contains(type) && type.IsValueType && !type.IsEnum)
                {
                    foreach (var ctor in type.GetConstructors())
                    {
                        var args = ctor.GetParameters();
                        if (args.Length != 3 || excluded(ctor) || ctor.IsDefined(typeof(ObsoleteAttribute), false) ||
                            args.Any(a => !values.Contains(a.ParameterType) || Name(a.ParameterType)==null)) continue;
                        var names = args.Select(a => Name(a.ParameterType)).ToArray();
                        members.Add($"if (q.Kind == Operation.Constructor && q.A == typeof({names[0]}) && q.B == typeof({names[1]}) && q.C == typeof({names[2]}))\n" +
                            $"                {{\n                    q.Constructor = Create<{string.Join(", ",names)}, {owner}>(q.Translator,(a,b,c) => new {owner}(a,b,c));\n                    return;\n                }}");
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
                    layouts.Add($"if (q.Kind == {condition} && q.B == {Slot(1)} && q.Result == typeof({result}) && q.C == {Slot(2)} && q.D == {Slot(3)})\n" +
                        "            {\n                if (q.Probe) q.Found = true; else q.Factory = " + name + ";\n                return;\n            }");
                }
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
                        NativeOnly=nativeOnly, LayoutId=layoutId,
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

        sealed class Owner { internal string Name, Key, Body; internal List<string> Fields; internal int Adapters; internal bool NativeOnly; internal int LayoutId; }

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
                    bool wrapItem = !childManaged && item.NativeOnly;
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
                }
                if (wrapBody) code.WriteLine("#endif");
                Close(code);
            }
            if (nested) Close(code);
            if (wrapMethod) code.WriteLine("#endif");
        }
    }
}
