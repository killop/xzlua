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
        readonly bool function, nil, table;

        internal InputCheck(ObjectTranslator translator, Type type)
        {
            this.translator = translator;
            this.type = type;
            function = !type.IsAbstract() && typeof(Delegate).IsAssignableFrom(type);
            nil = !type.IsValueType();
            table = !function && !type.IsEnum() &&
                (type.IsInterface() || type.IsValueType() || type.IsArray ||
                 (type.IsClass() && type.GetConstructor(Type.EmptyTypes) != null));
        }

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
                    if (actual == null || !type.IsAssignableFrom(actual)) return false;
                    // GetObject unwraps RawObject. Inline structs and custom
                    // getters also need their original conversion after selection.
                    if (fromPool && !(value is RawObject)) pooled = value;
                    return true;
                default: return false;
            }
        }
    }

    public partial class ObjectTranslator
    {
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
