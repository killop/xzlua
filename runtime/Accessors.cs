using System;
using System.Reflection;
using LuaCSFunction = XLua.LuaDLL.lua_CSFunction;

namespace XLua
{
    public partial class ObjectTranslator
    {
        internal bool UsesDefaultCodec(Type type) =>
            type == null || type == typeof(void) || (!HasCustomCaster(type) && !HasUserCustomPush(type));

        // Reference receivers can use the translator directly. Respect every
        // built-in and environment-registered reader before taking that route.
        internal bool PlainReceiver(Type type) =>
            !type.IsValueType && !Builtins.Read.ContainsKey(type) &&
            !HasCustomCaster(type) &&
            (get_func_with_type == null || !get_func_with_type.ContainsKey(type));

        internal T Receiver<T>(IntPtr state, int slot) =>
            SafeGetCSObj(state, slot) is T value ? value :
                throw new InvalidCastException("Invalid receiver for " + typeof(T));

        internal Func<IntPtr, int, T> Reader<T>(bool receiver = false) => Reader<T>(receiver, out _);

        internal Func<IntPtr, int, T> Reader<T>(bool receiver, out bool ordinary)
        {
            ordinary = false;
            if (!receiver && HasCustomCaster(typeof(T)))
                return (s, i) => (T)GetObject(s, i, typeof(T));
#if !XZLUA_FRESH_STRINGS
            if (!receiver && typeof(T) == typeof(string))
                return (Func<IntPtr,int,T>)(object)new Func<IntPtr,int,string>(ReadShortText);
#endif
            if (tryGetGetFuncByType(out Func<IntPtr,int,T> read))
                return read;
            ordinary = true;
            if (receiver)
                return Receiver<T>;
            return (s, i) => (T)GetObject(s, i, typeof(T));
        }

        internal Func<IntPtr, int, T> FieldReader<T>()
        {
            var read = Reader<T>();
            if (!typeof(T).IsPrimitive || HasCustomCaster(typeof(T))) return read;
            return (s, i) =>
            {
                if (LuaDLL.Lua.lua_type(s, i) == LuaTypes.LUA_TUSERDATA)
                {
                    object boxed = GetObject(s, i, typeof(T));
                    if (boxed is T typed) return typed;
                    throw new InvalidCastException("Expected type " + typeof(T));
                }
                return read(s, i);
            };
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

    public abstract partial class SignatureCalls
    {
        // Fields have no MethodInfo to bind a delegate to. Generated entries
        // contain only CLR accessors and use the same codecs as method plans.
        protected static LuaCSFunction Getter<O,V>(ObjectTranslator t, Func<O,V> getter)
        {
            int ver = t.codecVersion;
            var read = t.Reader<O>(true);
            var write = t.Writer<V>();
            return s =>
            {
                if (ver != t.codecVersion)
                {
                    ver = t.codecVersion;
                    read = t.Reader<O>(true);
                    write = t.Writer<V>();
                }
                t.WriteField(s, write, getter(read(s, 1)));
                return 1;
            };
        }

        protected static LuaCSFunction Setter<O,V>(ObjectTranslator t, Action<O,V> setter)
        {
            int ver = t.codecVersion;
            var read = t.Reader<O>(true);
            var value = t.FieldReader<V>();
            return s =>
            {
                if (ver != t.codecVersion)
                {
                    ver = t.codecVersion;
                    read = t.Reader<O>(true);
                    value = t.FieldReader<V>();
                }
                setter(read(s, 1), value(s, 2));
                return 0;
            };
        }

        protected static LuaCSFunction StaticGetter<V>(ObjectTranslator t, Func<V> getter)
        {
            int ver = t.codecVersion;
            var write = t.Writer<V>();
            return s =>
            {
                if (ver != t.codecVersion)
                {
                    ver = t.codecVersion;
                    write = t.Writer<V>();
                }
                write(s, getter());
                return 1;
            };
        }

        protected static LuaCSFunction StaticSetter<V>(ObjectTranslator t, Action<V> setter)
        {
            int ver = t.codecVersion;
            var read = t.FieldReader<V>();
            return s =>
            {
                if (ver != t.codecVersion)
                {
                    ver = t.codecVersion;
                    read = t.FieldReader<V>();
                }
                setter(read(s, 1));
                return 0;
            };
        }

        protected static Invoke Create<A,B,C,R>(ObjectTranslator t, Func<A,B,C,R> create)
        {
            int ver = t.codecVersion;
            var a=t.Reader<A>();
            var b=t.Reader<B>();
            var c=t.Reader<C>();
            var write=t.Writer<R>();
            return (IntPtr s, in Inputs _) =>
            {
                if (ver != t.codecVersion)
                {
                    ver = t.codecVersion;
                    a = t.Reader<A>();
                    b = t.Reader<B>();
                    c = t.Reader<C>();
                    write = t.Writer<R>();
                }
                write(s, create(a(s, 2), b(s, 3), c(s, 4)));
                return 1;
            };
        }

        // Compatibility with generated Register bodies predating the lookup index.
        static Lookup Describe(FieldInfo field, bool writing)
        {
            var q = new Lookup { Kind=Operation.Field, Owner=field.DeclaringType, Name=field.Name, Writing=writing };
            module?.Find(ref q);
            return q;
        }

        internal static bool HasField(FieldInfo field) =>
            Describe(field,false).Found;

        internal static LuaCSFunction Accessor(ObjectTranslator t, FieldInfo field, bool writing)
        {
            var q = new Lookup { Kind=Operation.Field, Owner=field.DeclaringType, Name=field.Name,
                                  Writing=writing, Translator=t, Member=field };
            module?.Find(ref q);
            if (q.Accessor != null) XZDiagnostics.BoundField();
            return q.Accessor;
        }
    }
}
