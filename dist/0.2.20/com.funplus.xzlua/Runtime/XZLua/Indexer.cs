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
            var candidates = new List<MemberInfo>();
            foreach (var property in properties)
            {
                var keys = property.GetIndexParameters();
                if (keys.Length != 1 || keys[0].ParameterType.IsAssignableFrom(typeof(string))) continue;
                var accessor = writing ? property.GetSetMethod(nonPublic) : property.GetGetMethod(nonPublic);
                if (accessor != null && !accessor.IsStatic) candidates.Add(accessor);
            }
            if (candidates.Count == 0) return null;
            var plan = translator.methodWrapsCache._GenMethodWrap(owner, writing ? "set_Item" : "get_Item", candidates);
            plan.IsIndexer = true;
            return plan.Call;
        }

        internal bool IsIndexer { get; private set; }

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
