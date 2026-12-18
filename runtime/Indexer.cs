using System;
using System.Collections.Generic;
using System.Reflection;
using Lua = XLua.LuaDLL.Lua;
using LuaCSFunction = XLua.LuaDLL.lua_CSFunction;

namespace XLua
{
    public partial class MethodWrap
    {
        // Non-string indexers have an extra success result consumed by the xLua
        // metatable. All matching and argument conversion is shared with methods.
        internal static LuaCSFunction Indexer(ObjectTranslator translator, Type owner,
            List<PropertyInfo> properties, bool writing, BindingFlags access)
        {
            bool nonPublic = (access & BindingFlags.NonPublic) != 0;
            bool nonPublicOnly = nonPublic && (access & BindingFlags.Public) == 0;
            IEnumerable<PropertyInfo> source = nonPublicOnly
                ? (IEnumerable<PropertyInfo>)owner.GetProperties(
                    BindingFlags.DeclaredOnly | BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                : properties;
            var candidates = new List<MemberInfo>();
            var setterSlots = writing ? new List<IndexerSlot>() : null;
            bool hasNonPublic = false;
            foreach (var property in source)
            {
                var keys = property.GetIndexParameters();
                if (keys.Length != 1 || keys[0].ParameterType.IsAssignableFrom(typeof(string))) continue;
                var accessor = writing ? property.GetSetMethod(nonPublic) : property.GetGetMethod(nonPublic);
                if (accessor != null && !accessor.IsStatic)
                {
                    int candidateIndex = candidates.Count;
                    candidates.Add(accessor);
                    if (!accessor.IsPublic) hasNonPublic = true;
                    if (writing)
                    {
                        var keyType = keys[0].ParameterType;
                        setterSlots.Add(new IndexerSlot
                        {
                            KeyType = keyType,
                            KeyPacked = keyType.IsValueType && !keyType.IsPrimitive,
                            CandidateIndex = candidateIndex,
                        });
                    }
                }
                else if (writing)
                {
                    var getter = property.GetGetMethod(nonPublic);
                    if (getter != null && !getter.IsStatic)
                    {
                        var inheritedSetter = FindInheritedIndexerSetter(property, getter, keys[0].ParameterType, nonPublic);
                        if (inheritedSetter != null)
                        {
                            int candidateIndex = candidates.Count;
                            candidates.Add(inheritedSetter);
                            if (!inheritedSetter.IsPublic) hasNonPublic = true;
                            var keyType = keys[0].ParameterType;
                            setterSlots.Add(new IndexerSlot
                            {
                                KeyType = keyType,
                                KeyPacked = keyType.IsValueType && !keyType.IsPrimitive,
                                CandidateIndex = candidateIndex,
                            });
                            continue;
                        }
                        if (!getter.IsPublic) hasNonPublic = true;
                        var keyType2 = keys[0].ParameterType;
                        setterSlots.Add(new IndexerSlot
                        {
                            KeyType = keyType2,
                            KeyPacked = keyType2.IsValueType && !keyType2.IsPrimitive,
                            CandidateIndex = -1,
                        });
                    }
                }
            }
            if ((writing ? setterSlots.Count == 0 : candidates.Count == 0) || (nonPublicOnly && !hasNonPublic)) return null;
            var plan = translator.methodWrapsCache._GenMethodWrap(owner, writing ? "set_Item" : "get_Item", candidates);
            plan.IsIndexer = true;
            plan.IsIndexerSetter = writing;
            if (writing)
            {
                plan.IndexerOwner = owner;
                plan.IndexerTranslator = translator;
                plan.IndexerSlots = setterSlots.ToArray();
            }
            return plan.Call;
        }

        static MethodInfo FindInheritedIndexerSetter(PropertyInfo property, MethodInfo getter, Type keyType, bool nonPublic)
        {
            if (property == null || getter == null || !getter.IsVirtual || (getter.Attributes & MethodAttributes.NewSlot) != 0)
                return null;
            var baseDef = getter.GetBaseDefinition();
            if (baseDef == null || baseDef == getter) return null;
            for (var cur = property.DeclaringType?.BaseType; cur != null; cur = cur.BaseType)
            {
                var baseProps = cur.GetProperties(
                    BindingFlags.DeclaredOnly | BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
                for (int i = 0; i < baseProps.Length; ++i)
                {
                    var bp = baseProps[i];
                    var bk = bp.GetIndexParameters();
                    if (bk.Length != 1 || bk[0].ParameterType != keyType) continue;
                    var bg = bp.GetGetMethod(true);
                    if (bg == null || bg.IsStatic || bg.GetBaseDefinition() != baseDef) continue;
                    var bs = bp.GetSetMethod(nonPublic);
                    if (bs != null && !bs.IsStatic) return bs;
                }
            }
            return null;
        }

        internal static void UpdatePrivateIndexers(IntPtr L, Type type, LuaCSFunction itemGetter, LuaCSFunction itemSetter)
        {
            if (itemGetter == null && itemSetter == null) return;
            var translator = ObjectTranslatorPool.Instance.Find(L);
            if (itemGetter != null)
                SetIndexerUpvalue(L, translator, type, Utils.LuaIndexsFieldName, 3, itemGetter);
            if (itemSetter != null)
                SetIndexerUpvalue(L, translator, type, Utils.LuaNewIndexsFieldName, 2, itemSetter);
        }

        static void SetIndexerUpvalue(IntPtr L, ObjectTranslator translator, Type type,
            string registryField, int upvalueIndex, LuaCSFunction fn)
        {
            int saved = Lua.lua_gettop(L);
            Lua.xlua_pushasciistring(L, registryField);
            Lua.lua_rawget(L, LuaIndexes.LUA_REGISTRYINDEX);
            if (Lua.lua_istable(L, -1))
            {
                translator.Push(L, type);
                Lua.lua_rawget(L, -2);
                if (Lua.lua_isfunction(L, -1))
                {
                    translator.PushFixCSFunction(L, fn);
                    Lua.lua_setupvalue(L, -2, upvalueIndex);
                }
            }
            Lua.lua_settop(L, saved);
        }

        internal struct IndexerSlot
        {
            internal Type KeyType;
            internal ObjectCheck KeyCheck;
            internal bool KeyPacked;
            internal int CandidateIndex;
        }

        internal bool IsIndexer { get; private set; }
        internal bool IsIndexerSetter { get; private set; }
        internal Type IndexerOwner { get; private set; }
        internal ObjectTranslator IndexerTranslator { get; private set; }
        internal IndexerSlot[] IndexerSlots { get; private set; }
    }

    internal static class StaticCallbackCache
    {
        static readonly Dictionary<MethodInfo, KeyValuePair<LuaCSFunction, IntPtr>> Cache =
            new Dictionary<MethodInfo, KeyValuePair<LuaCSFunction, IntPtr>>(16);

        internal static IntPtr PointerFor(LuaCSFunction fn)
        {
            if (fn != null && fn.Target == null)
            {
                var method = fn.Method;
                lock (Cache)
                {
                    if (Cache.TryGetValue(method, out var existing))
                        return existing.Value;
                    IntPtr ptr = System.Runtime.InteropServices.Marshal.GetFunctionPointerForDelegate(fn);
                    Cache[method] = new KeyValuePair<LuaCSFunction, IntPtr>(fn, ptr);
                    return ptr;
                }
            }
            return System.Runtime.InteropServices.Marshal.GetFunctionPointerForDelegate(fn);
        }
    }

    public partial class MethodWrap
    {

        static int FinishIndex(IntPtr state, OverloadMethodWrap selected, in SignatureCalls.Inputs values)
        {
            int count = selected != null ? selected.Call(state, in values) : 0;
            Lua.lua_pushboolean(state,selected != null);
            if (count != 0) Lua.lua_insert(state,-1-count);
            return count+1;
        }
    }

    public abstract partial class SignatureCalls
    {
        delegate R WithOut<O,A,V,R>(O receiver, A input, out V value);

        protected static Invoke ResultPair<O,A,V,R>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<WithOut<O,A,V,R>>(m);
            if (f == null) return null;
            var read = inputs.Reader<O>(1);
            var input = inputs.Reader<A>(2);
            var first = t.Writer<R>();
            var second = t.Writer<V>();
            return (IntPtr state, in Inputs values) =>
            {
                R result = f(read(state,1), values.Read(input,state,2), out V value);
                first(state,result);
                second(state,value);
                return 2;
            };
        }
    }
}
