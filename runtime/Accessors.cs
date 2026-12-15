using System;
using System.Collections.Generic;
using System.Reflection;
using LuaCSFunction = XLua.LuaDLL.lua_CSFunction;

namespace XLua
{
    public partial class ObjectTranslator
    {
        internal Func<IntPtr, int, T> Reader<T>(bool receiver = false)
        {
#if !XZLUA_FRESH_STRINGS
            if (!receiver && typeof(T) == typeof(string))
                return (Func<IntPtr,int,T>)(object)new Func<IntPtr,int,string>(ReadShortText);
#endif
            if (tryGetGetFuncByType(out Func<IntPtr,int,T> read))
                return read;
            if (receiver)
                return (s, i) => SafeGetCSObj(s, i) is T value ? value :
                    throw new InvalidCastException("Invalid receiver for " + typeof(T));
            return (s, i) => (T)GetObject(s, i, typeof(T));
        }

        partial void ObserveField<T>(IntPtr state, T value);

        internal void WriteField<T>(IntPtr state, Action<IntPtr,T> write, T value)
        {
            write(state,value);
            ObserveField(state,value);
        }

        internal Action<IntPtr, T> Writer<T>()
        {
            if (typeof(T) == typeof(string))
                return (Action<IntPtr,T>)(object)new Action<IntPtr,string>(WriteShortText);
            if (tryGetPushFuncByType(out Action<IntPtr,T> write))
                return write;
            return (s, v) => PushAny(s, v);
        }
    }

    internal static partial class SignatureCalls
    {
        // Fields have no MethodInfo to bind a delegate to. Generated entries
        // contain only CLR accessors and use the same codecs as method plans.
        delegate LuaCSFunction FieldFactory(ObjectTranslator translator);
        static readonly Dictionary<(Type, string, bool),FieldFactory> fields =
            new Dictionary<(Type, string, bool),FieldFactory>();
        static readonly Dictionary<(Type, Type, Type, Type),Func<ObjectTranslator,Invoke>> constructors =
            new Dictionary<(Type, Type, Type, Type),Func<ObjectTranslator,Invoke>>();

        static void Field<O,V>(string name, Func<O,V> getter, Action<O,V> setter)
        {
            fields[(typeof(O), name, false)] = t =>
            {
                var read = t.Reader<O>(true);
                var write = t.Writer<V>();
                return s => { t.WriteField(s, write, getter(read(s, 1))); return 1; };
            };
            if (setter != null)
                fields[(typeof(O), name, true)] = t =>
                {
                    var read = t.Reader<O>(true);
                    var value = t.Reader<V>();
                    return s => { setter(read(s, 1), value(s, 2)); return 0; };
                };
        }

        static void StaticField<O,V>(string name, Func<V> getter, Action<V> setter)
        {
            fields[(typeof(O), name, false)] = t =>
            {
                var write = t.Writer<V>();
                return s => { write(s, getter()); return 1; };
            };
            if (setter != null)
                fields[(typeof(O), name, true)] = t =>
                {
                    var read = t.Reader<V>();
                    return s => { setter(read(s, 1)); return 0; };
                };
        }

        static void Construct<A,B,C,R>(Func<A,B,C,R> create)
        {
            constructors[(typeof(R),typeof(A),typeof(B),typeof(C))] = t =>
            {
                var a=t.Reader<A>();
                var b=t.Reader<B>();
                var c=t.Reader<C>();
                var write=t.Writer<R>();
                return s => { write(s, create(a(s, 2), b(s, 3), c(s, 4))); return 1; };
            };
        }

        internal static bool HasField(FieldInfo field) =>
            fields.ContainsKey((field.DeclaringType,field.Name,false));

        internal static LuaCSFunction Accessor(ObjectTranslator t, FieldInfo field, bool writing)
        {
            if (fields.TryGetValue((field.DeclaringType, field.Name, writing), out var factory))
                return factory(t);
            return null;
        }
    }
}
