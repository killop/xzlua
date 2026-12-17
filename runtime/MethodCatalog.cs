#if ENABLE_IL2CPP && ((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX || UNITY_STANDALONE_LINUX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && (!UNITY_2023_1_OR_NEWER || XZLUA_FORCE_NATIVE_ABI) && !UNITY_EDITOR && !HOTFIX_ENABLE && !XZLUA_REFLECTION_CATALOG
#define XZLUA_METADATA_NAMES
#endif
using System;
using System.Collections.Generic;
using System.Reflection;
using Lua = XLua.LuaDLL.Lua;
using System.Runtime.InteropServices;

namespace XLua
{
    public static partial class Utils
    {
        static bool EventAccessor(string name) =>
            name.StartsWith("add_",StringComparison.Ordinal) || name.StartsWith("remove_",StringComparison.Ordinal);

        // This is a metadata reader, not an alternative invocation path. Read
        // the loaded Player's own declared names, never an Editor snapshot.
        // If the entire declaration set cannot be described, publish nothing.
        static Dictionary<MethodKey,ObjectTranslator.MethodSet> ReadNames(Type type, ObjectTranslator translator,
            IntPtr state,int methods,int mt,int cls,int getters,int setters,out bool singleDefault,out bool prepared)
        {
            singleDefault = prepared = false;
#if XZLUA_METADATA_NAMES
            if (IntPtr.Size != 8 || !translator.NativeBindingActive || !metadataAvailable || !type.IsClass || type.IsGenericType || type.HasElementType ||
                type.GetType() != typeof(object).GetType()) return null;
            try
            {
                var owner = il2cpp_class_from_type(type.TypeHandle.Value);
                if (owner == IntPtr.Zero) return null;
                var iter = IntPtr.Zero;
                var names = new Dictionary<MethodKey,ObjectTranslator.MethodSet>();
                List<string> events = null;
                bool simple = translator.CanDelayNames() && !typeof(UnityEngine.Object).IsAssignableFrom(type)
                    && !typeof(Delegate).IsAssignableFrom(type);
                int constructors = 0;
                IntPtr constructor = IntPtr.Zero;
                for (;;)
                {
                    var method = il2cpp_class_get_methods(owner,ref iter);
                    if (method == IntPtr.Zero) break;
                    var attr = il2cpp_method_get_flags(method,out _);
                    if ((attr & MethodAttributes.MemberAccessMask) != MethodAttributes.Public) continue;
                    // Virtual slot suppression, special members and overloads
                    // stay with the normal reflection discovery code.
                    if ((attr & MethodAttributes.Virtual) != 0) return null;
                    var name = translator.MetadataName(il2cpp_method_get_name(method));
                    if (string.IsNullOrEmpty(name)) return null;
                    if ((attr & MethodAttributes.RTSpecialName) != 0 &&
                        (name == ".ctor" || name == ".cctor"))
                    {
                        if (name == ".ctor") { ++constructors; constructor = method; }
                        continue;
                    }
                    if ((attr & MethodAttributes.SpecialName) != 0)
                    {
                        if (EventAccessor(name))
                        {
                            if ((attr & MethodAttributes.Static) != 0) simple = false;
                            if (simple && name.StartsWith("add_",StringComparison.Ordinal))
                            {
                                if (events == null) events = new List<string>();
                                events.Add(name.Substring(4));
                            }
                            continue;
                        }
                        return null;
                    }
                    if (EventAccessor(name) || name.StartsWith("op_",StringComparison.Ordinal)) return null;
                    var key = new MethodKey { Name=name, IsStatic=(attr & MethodAttributes.Static) != 0 };
                    if (names.ContainsKey(key)) return null;
                    names.Add(key,default);
                }
                singleDefault = constructors == 1 && !type.IsAbstract &&
                    il2cpp_method_get_param_count(constructor) == 0;
                // Validate the entire declaration before mutating any Lua table.
                if (simple && ReadMembers(owner,type,translator,events,names,out var fields))
                {
                    translator.PublishMembers(state,type,methods,mt,cls,getters,setters,fields,events);
                    prepared = true;
                }
                XZDiagnostics.ReadNames(names.Count);
                // Only unambiguous instance names. Static exports, operators,
                // overloads and private expansion use the normal table.
                // One Lua integer records the published set. Smaller groups
                // are cheaper to publish eagerly, larger ones use the original path.
                if (names.Count >= 8 && names.Count <= 64 && translator.CanDelayNames())
                {
                    var previous = translator.recentNames;
                    bool same = previous != null && previous.Length == names.Count;
                    int i = 0;
                    foreach (var pair in names)
                    {
                        if (pair.Key.IsStatic) return names;
                        if (same && previous[i++] != pair.Key.Name) same = false;
                    }
                    if (!same)
                    {
                        previous = new string[names.Count];
                        i = 0;
                        foreach (var pair in names) previous[i++] = pair.Key.Name;
                    }
                    translator.PublishNames(state,methods,type,previous);
                    names.Clear();
                }
                return names;
            }
            catch (EntryPointNotFoundException) { metadataAvailable = false; }
            catch (DllNotFoundException) { metadataAvailable = false; }
#endif
            return null;
        }

#if XZLUA_METADATA_NAMES
        // Keep the fixed storage layout and the managed fallback behind the
        // same generated signature lookup. No reflection object survives here.
        internal sealed class DeclaredField
        {
            internal readonly string Name;
            internal readonly Type Value;
            internal readonly bool Write;
            internal DeclaredField(string name,Type value,bool write) { Name=name; Value=value; Write=write; }
        }

        static bool ReadMembers(IntPtr owner,Type type,ObjectTranslator translator,List<string> events,
            Dictionary<MethodKey,ObjectTranslator.MethodSet> methods,out List<DeclaredField> fields)
        {
            fields = null;
            var iter = IntPtr.Zero;
            int count = 0;
            while (il2cpp_class_get_events(owner,ref iter) != IntPtr.Zero) ++count;
            // A hidden or stripped accessor, a collision, or a missing
            // generated declaration sends the whole set to normal discovery.
            if (count != (events?.Count ?? 0)) return false;
            if (events != null)
                foreach (var name in events)
                    if (!SignatureCalls.HasEvent(type,name) || methods.ContainsKey(new MethodKey { Name=name }) ||
                        il2cpp_class_get_method_from_name(owner,"remove_"+name,1) == IntPtr.Zero) return false;

            iter = IntPtr.Zero;
            for (;;)
            {
                var entry = il2cpp_class_get_fields(owner,ref iter);
                if (entry == IntPtr.Zero) return true;
                var flags = il2cpp_field_get_flags(entry);
                if ((flags & FieldAttributes.FieldAccessMask) != FieldAttributes.Public) continue;
                if ((flags & (FieldAttributes.Static | FieldAttributes.Literal | FieldAttributes.SpecialName)) != 0)
                    return false;
                var name = translator.MetadataName(il2cpp_field_get_name(entry));
                if (string.IsNullOrEmpty(name) || (events != null && events.Contains(name))) return false;
                bool write = (flags & FieldAttributes.InitOnly) == 0;
                var value = SignatureCalls.InstanceField(type,name,write);
                if (value == null || !il2cpp_type_equals(il2cpp_field_get_type(entry),value.TypeHandle.Value))
                    return false;
                if (fields == null) fields = new List<DeclaredField>();
                fields.Add(new DeclaredField(name,value,write));
            }
        }

        static volatile bool metadataAvailable = true;
#if (UNITY_IOS || (UNITY_PS5 && !XZLUA_PS5_PRX)) && !UNITY_EDITOR
        const string Player = "__Internal";
#elif UNITY_ANDROID && !UNITY_EDITOR
        const string Player = "libil2cpp";
#else
        const string Player = "GameAssembly";
#endif
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)]
        static extern IntPtr il2cpp_class_from_type(IntPtr type);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)]
        static extern IntPtr il2cpp_class_get_methods(IntPtr owner, ref IntPtr iter);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)]
        static extern IntPtr il2cpp_method_get_name(IntPtr method);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)]
        static extern MethodAttributes il2cpp_method_get_flags(IntPtr method, out uint implementation);
        // Only the catalog's unambiguous public instance entries reach this
        // reader. Decode the Player's method without allocating reflection
        // objects for every declaring type. Missing metadata means a miss.
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_class_get_method_from_name(IntPtr owner,string name,int count);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_method_get_declaring_type(IntPtr method);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] [return: MarshalAs(UnmanagedType.I1)] static extern bool il2cpp_method_is_generic(IntPtr method);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] internal static extern uint il2cpp_method_get_param_count(IntPtr method);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_method_get_param(IntPtr method,uint pos);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_method_get_return_type(IntPtr method);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern ParameterAttributes il2cpp_type_get_attrs(IntPtr type);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_class_get_events(IntPtr owner,ref IntPtr iter);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_class_get_fields(IntPtr owner,ref IntPtr iter);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern FieldAttributes il2cpp_field_get_flags(IntPtr field);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_field_get_name(IntPtr field);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr il2cpp_field_get_type(IntPtr field);
        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] [return: MarshalAs(UnmanagedType.I1)]
        static extern bool il2cpp_type_equals(IntPtr a,IntPtr b);

        [DllImport(Player,CallingConvention=CallingConvention.Cdecl)] [return: MarshalAs(UnmanagedType.I1)]
        static extern bool il2cpp_type_is_byref(IntPtr type);

        internal static IntPtr CatalogAction(Type type,string name,int top,out Type argument)
        {
            argument = null;
            if (IntPtr.Size != 8) return IntPtr.Zero;
            var owner = il2cpp_class_from_type(type.TypeHandle.Value);
            if (owner == IntPtr.Zero) return IntPtr.Zero;
            const MethodAttributes mask = MethodAttributes.MemberAccessMask | MethodAttributes.Static |
                MethodAttributes.SpecialName | MethodAttributes.Virtual;
            IntPtr iter = IntPtr.Zero;
            IntPtr method = IntPtr.Zero;
            while (true)
            {
                var candidate = il2cpp_class_get_methods(owner, ref iter);
                if (candidate == IntPtr.Zero) break;
                if (il2cpp_method_get_declaring_type(candidate) != owner || il2cpp_method_is_generic(candidate)) continue;
                var flags = il2cpp_method_get_flags(candidate, out _);
                if ((flags & mask) != MethodAttributes.Public) continue;
                if (Marshal.PtrToStringUTF8(il2cpp_method_get_name(candidate)) != name) continue;
                if (il2cpp_method_get_param_count(candidate) != top - 1) continue;
                if (method != IntPtr.Zero) return IntPtr.Zero; // overloaded same arity
                method = candidate;
            }
            if (method == IntPtr.Zero) return IntPtr.Zero;
            if (il2cpp_type_is_byref(il2cpp_method_get_return_type(method)) ||
                !il2cpp_type_equals(il2cpp_method_get_return_type(method),typeof(void).TypeHandle.Value)) return IntPtr.Zero;
            if (top == 1) return method;
            var param = il2cpp_method_get_param(method,0);
            if (param == IntPtr.Zero || il2cpp_type_is_byref(param) || (il2cpp_type_get_attrs(param) &
                (ParameterAttributes.Optional|ParameterAttributes.Out)) != 0) return IntPtr.Zero;
            if (il2cpp_type_equals(param,typeof(int).TypeHandle.Value)) argument = typeof(int);
            else if (il2cpp_type_equals(param,typeof(float).TypeHandle.Value)) argument = typeof(float);
            else if (il2cpp_type_equals(param,typeof(double).TypeHandle.Value)) argument = typeof(double);
            else return IntPtr.Zero;
            return method;
        }
#endif
    }

    public partial class ObjectTranslator
    {
        // IL2CPP method names are stable metadata strings. Share repeated
        // names within this environment only. Never cache instance handles.
        IntPtr[] metadataNameKeys;
        string[] metadataNameValues;
        int metadataNameCount;
        partial void DeclareField(IntPtr state,Type type,int mt,int cls,string name,Type fieldType,bool write);

#if XZLUA_METADATA_NAMES
        internal void PublishMembers(IntPtr state,Type owner,int methods,int mt,int cls,int getters,int setters,
            List<Utils.DeclaredField> fields,List<string> events)
        {
            Lua.lua_checkstack(state,2);
            if (fields != null)
                foreach (var field in fields)
                {
                    DeclareField(state,owner,mt,cls,field.Name,field.Value,field.Write);
                    Lua.xlua_pushasciistring(state,field.Name);
                    PushDeclaredField(state,owner,field.Name,false);
                    Lua.lua_rawset(state,getters);
                    Lua.xlua_pushasciistring(state,field.Name);
                    PushDeclaredField(state,owner,field.Name,true);
                    Lua.lua_rawset(state,setters);
                }
            if (events != null)
                foreach (var name in events)
                {
                    Lua.xlua_pushasciistring(state,name);
                    PushDeclaredEvent(state,owner,name);
                    Lua.lua_rawset(state,methods);
                }
        }

        internal string MetadataName(IntPtr address)
        {
            if (address == IntPtr.Zero) return null;
            const int Mask = 2047;
            if (metadataNameKeys == null)
            {
                metadataNameKeys = new IntPtr[Mask + 1];
                metadataNameValues = new string[Mask + 1];
            }
            long raw = address.ToInt64();
            int pos = (int)((raw ^ (raw >> 16)) & Mask);
            for (;;)
            {
                var k = metadataNameKeys[pos];
                if (k == address) return metadataNameValues[pos];
                if (k == IntPtr.Zero) break;
                pos = (pos + 1) & Mask;
            }
            var name = Marshal.PtrToStringUTF8(address);
            if (metadataNameCount < 1024)
            {
                metadataNameKeys[pos] = address;
                metadataNameValues[pos] = name;
                ++metadataNameCount;
            }
            return name;
        }
#endif
    }

    public static partial class XZDiagnostics
    {
        public static long DeferredNames, ResolvedNames;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void ReadNames(int count) => DeferredNames += count;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void ResolvedName() => ++ResolvedNames;
    }
}
