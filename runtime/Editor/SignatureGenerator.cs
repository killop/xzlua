using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;

// Generate AOT roots for unique open signatures. This file never emits a
// type loader or mentions a method name in the generated call path.
namespace CSObjectWrapEditor
{
    static class SignatureGenerator
    {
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
                typeof(int), typeof(double), typeof(float), typeof(string), typeof(bool)
            };
            var calls = new SortedSet<string>(StringComparer.Ordinal);
            var methods = new SortedDictionary<string, SortedSet<string>>(StringComparer.Ordinal);
            foreach (var type in types.Distinct())
            {
                if (Name(type) == null) continue;
                var flags = BindingFlags.Public | BindingFlags.DeclaredOnly | BindingFlags.Static | BindingFlags.Instance;
                string owner = Name(type);
                if (!type.IsAbstract || !type.IsSealed)
                {
                    foreach (var f in type.GetFields(flags))
                    {
                        if (f.IsLiteral || f.GetRequiredCustomModifiers().Length != 0 || excludedField(f) || f.IsDefined(typeof(ObsoleteAttribute), false) ||
                            Name(f.FieldType) == null || !values.Contains(f.FieldType) ||
                            !System.Text.RegularExpressions.Regex.IsMatch(f.Name, @"^[a-zA-Z_]\w*$")) continue;
                        string signature = $"<{owner}, {Name(f.FieldType)}>(\"{f.Name}\", ";
                        string access = (f.IsStatic ? owner : "o") + ".@" + f.Name;
                        string getter = (f.IsStatic ? "() => " : "o => ") + access;
                        string setter = f.IsInitOnly || type.IsValueType ? "null" :
                            (f.IsStatic ? "v => " : "(o, v) => ") + access + " = v";
                        calls.Add("            " + (f.IsStatic ? "StaticField" : "Field") +
                                  signature + getter + ", " + setter + ");");
                    }
                }
                if (!type.IsValueType)
                {
                    foreach (var e in type.GetEvents(flags))
                    {
                        if (excludedField(e) || e.GetAddMethod() == null || e.GetAddMethod().IsStatic ||
                            e.IsDefined(typeof(ObsoleteAttribute), false)) continue;
                        var handler = e.EventHandlerType;
                        string argument = null;
                        if (handler == typeof(Action)) argument = "global::System.Action";
                        else if (handler.IsGenericType && handler.GetGenericTypeDefinition() == typeof(Action<>) &&
                            Name(handler.GetGenericArguments()[0]) != null)
                            argument = "global::System.Action<" + Name(handler.GetGenericArguments()[0]) + ">";
                        if (argument != null) calls.Add($"            Event<{owner}, {argument}>();");
                    }
                }
                if (values.Contains(type) && type.IsValueType && !type.IsEnum)
                {
                    foreach (var ctor in type.GetConstructors())
                    {
                        var args = ctor.GetParameters();
                        if (args.Length != 3 || excluded(ctor) || ctor.IsDefined(typeof(ObsoleteAttribute), false) ||
                            args.Any(a => !values.Contains(a.ParameterType) || Name(a.ParameterType)==null)) continue;
                        string signature = string.Join(", ", args.Select(a => Name(a.ParameterType)));
                        calls.Add($"            Construct<{signature}, {owner}>((a,b,c) => new {owner}(a,b,c));");
                    }
                }
                foreach (var m in type.GetMethods(flags))
                {
                    if ((!m.IsStatic && type.IsValueType) || m.IsGenericMethod || m.IsDefined(typeof(ObsoleteAttribute), false) || excluded(m)) continue;
                    var args = m.GetParameters();
                    if (args.Length + (m.IsStatic ? 0 : 1) > 3 ||
                        args.Any(a => a.IsOptional || a.IsDefined(typeof(ParamArrayAttribute), false))) continue;
                    var layout = args.Select(a => a.ParameterType).ToList();
                    bool pair = !m.IsStatic && args.Length == 2 && args[1].IsOut && !args[1].IsIn
                        && args[1].ParameterType.IsByRef && !args[0].ParameterType.IsByRef
                        && m.ReturnType != typeof(void);
                    if (pair) layout[1] = layout[1].GetElementType();
                    if (!m.IsStatic) layout.Insert(0, type);
                    if (m.ReturnType != typeof(void)) layout.Add(m.ReturnType);
                    if (layout.Any(t => Name(t) == null || (!values.Contains(t) && (t.IsValueType || t.IsInterface))))
                        continue;
                    var name = pair ? "ResultPair" : m.ReturnType == typeof(void) ? "Procedure" : "Function";
                    if (layout.Count != 0) name += "<" + string.Join(", ", layout.Select(Name)) + ">";
                    // Look up a signature only on first use. A static method group
                    // keeps the AOT root without constructing unused factories.
                    var result = m.ReturnType == typeof(void) ? "void" : Name(m.ReturnType);
                    if (m.ReturnType != typeof(void)) layout.RemoveAt(layout.Count - 1);
                    string Slot(int i) => i >= layout.Count ? "null" :
                        "typeof(" + Name(layout[i]) + ")" + (pair && i == 2 ? ".MakeByRefType()" : "");
                    string group = $"a == {Slot(0)}";
                    if (!methods.TryGetValue(group, out var signatures))
                        methods[group] = signatures = new SortedSet<string>(StringComparer.Ordinal);
                    signatures.Add($"                if (b == {Slot(1)} && r == typeof({result}) && c == {Slot(2)})\n" +
                        "                {\n                    factory = " + name +
                        ";\n                    return;\n                }");
                }
            }
            var groups = methods.Select(group =>
                "            if (" + group.Key + ")\n            {\n" +
                string.Join("\n", group.Value) + "\n                return;\n            }");
            Directory.CreateDirectory(folder);
            File.WriteAllText(Path.Combine(folder, "XZSignatures.g.cs"),
                "// Generated by XZLua. Open delegate signatures only.\nusing System;\nnamespace XLua\n{\n" +
                "    internal static partial class SignatureCalls\n    {\n" +
                "        static partial void Register()\n        {\n" +
                string.Join("\n", calls) + "\n        }\n" +
                "        static partial void Resolve(Type r, Type a, Type b, Type c, ref Factory factory)\n        {\n" +
                string.Join("\n", groups) + "\n        }\n    }\n}\n");
        }
    }
}
