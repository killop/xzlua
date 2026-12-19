using System;
using Lua = XLua.LuaDLL.Lua;

namespace XLua
{
    // xLua owns the special checkers and the per-environment cache. Its general
    // checker and the binding plan both enter this same tag dispatch.
    internal sealed class InputCheck
    {
        readonly ObjectTranslator translator;
        readonly Type type;
        readonly bool function, nil, table, tableLikeUserdata;

        internal InputCheck(ObjectTranslator translator, Type type)
        {
            this.translator = translator;
            this.type = type;
            function = !type.IsAbstract() && typeof(Delegate).IsAssignableFrom(type);
            nil = !type.IsValueType();
            table = !function && !type.IsEnum() &&
                (type.IsInterface() || type.IsValueType() || type.IsArray ||
                 (type.IsClass() && type.GetConstructor(Type.EmptyTypes) != null));
            tableLikeUserdata = table && !type.IsInterface();
        }

        internal bool AcceptsTable => table;
        internal bool Check(IntPtr state, int slot) => Match(state, slot, out _);

        internal bool Match(IntPtr state, int slot, out object pooled)
        {
            pooled = null;
            switch (Lua.lua_type(state, slot))
            {
                case LuaTypes.LUA_TNIL: return nil;
                case LuaTypes.LUA_TTABLE: return table;
                case LuaTypes.LUA_TFUNCTION: return function;
                case LuaTypes.LUA_TUSERDATA:
                    object value = translator.SafeGetCSObj(state, slot, out bool fromPool);
                    Type actual = value != null ? value.GetType() : translator.GetTypeOf(state, slot);
                    if (actual != null && type.IsAssignableFrom(actual))
                    {
                        // GetObject unwraps RawObject. Inline structs and custom
                        // getters also need their original conversion after selection.
                        if (fromPool && !(value is RawObject)) pooled = value;
                        return true;
                    }
                    if (tableLikeUserdata && !fromPool && actual == null &&
                        translator.MatchTableLikeUserdata(state, slot, type))
                        return true;
                    return false;
                default: return false;
            }
        }
    }

    public partial class ObjectTranslator
    {
        /// <summary>Optional host predicate identifying non-C# LUA_TUSERDATA proxies
        /// (such as binary config tables / FlatBuffers / Protobuf proxies) that behave
        /// like Lua tables via __index / __len / __pairs and can be marshaled to C#
        /// arrays, lists, dictionaries, or table-mapped structs/classes.</summary>
        public Func<IntPtr, int, Type, bool> IsTableLikeUserdata;

        internal bool MatchTableLikeUserdata(IntPtr state, int slot, Type targetType)
        {
            var predicate = IsTableLikeUserdata;
            if (predicate == null) return false;
            if (Lua.lua_type(state, slot) != LuaTypes.LUA_TUSERDATA) return false;
            if (Lua.xlua_tocsobj_safe(state, slot) != -1) return false;
            int top = Lua.lua_gettop(state);
            try
            {
                return predicate(state, slot, targetType);
            }
            finally
            {
                Lua.lua_settop(state, top);
            }
        }

        internal object SafeGetCSObj(IntPtr state, int slot, out bool fromPool)
        {
            int id = Lua.xlua_tocsobj_safe(state, slot);
            fromPool = id != -1;
            return getCsObj(state, slot, id);
        }
    }

    public abstract partial class SignatureCalls
    {
        // The generated signature index admits at most four Lua slots. Only
        // non-null pooled objects can be saved, so null means "use the reader".
        // This frame belongs to one candidate in one invocation, never a plan.
        protected internal struct Inputs
        {
            object first, second, third, fourth;

            internal void Save(int slot, object value)
            {
                switch (slot)
                {
                    case 1: first = value; break;
                    case 2: second = value; break;
                    case 3: third = value; break;
                    case 4: fourth = value; break;
                    default: throw new ArgumentOutOfRangeException(nameof(slot));
                }
            }

            internal readonly T First<T>(object reader, IntPtr state) =>
                reader is ObjectTranslator t ? t.Receiver<T>(state,1)
                    : Read((Func<IntPtr,int,T>)reader,state,1);

            [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.AggressiveInlining)]
            internal readonly T Read<T>(Func<IntPtr,int,T> read, IntPtr state, int slot)
            {
                object value = slot == 1 ? first : slot == 2 ? second : slot == 3 ? third : fourth;
                if (value != null)
                {
                    XZDiagnostics.ReusedInput();
                    return (T)value;
                }
                return read(state,slot);
            }
        }
    }
}
