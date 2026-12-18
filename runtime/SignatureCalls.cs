using System;
using System.Reflection;

namespace XLua
{
    // Open delegates keep the receiver on the Lua stack. No closed target is
    // retained by an execution plan and no argument array is used on this path.
    public abstract partial class SignatureCalls
    {
        protected internal delegate int Invoke(IntPtr state, in Inputs values);
        protected internal delegate Invoke Factory(ObjectTranslator translator, MethodInfo method, OverloadMethodWrap inputs);

        // The generated index is immutable. Requests live only during binding.
        // No state, receivers or translator-bound closures go into the index.
        protected enum Operation { Instance, Static, Field, Event, Constructor, EventName }
        protected struct Lookup
        {
            public Type Owner, A, B, C, D, Result;
            public Operation Kind;
            public Factory Factory;
            public ObjectTranslator Translator;
            public string Name;
            public bool Writing, Found, Probe;
            public LuaDLL.lua_CSFunction Accessor;
            public MethodInfo Method;
            public Action<object, Delegate> Event;
            public Invoke Constructor;

            internal FieldInfo Member;

            [System.Diagnostics.Conditional("XZLUA_MANAGED_FIELDS")]
            public void ManagedField<O,V>(Func<O,V> read, Action<O,V> write)
            {
                if (Translator != null)
                    Accessor = Writing ? Setter(Translator, write) : Getter(Translator, read);
            }

            // The same readers and writer service a rare managed fallback.
            // The runtime field descriptor supplies the checked receiver type.
            public void BindField<V>()
            {
                if (Probe) { Result = typeof(V); return; }
                if (Accessor != null || Translator == null) return;
                var t = Translator;
                var field = Member;
                var owner = Owner;
                if (field == null || field.FieldType != typeof(V) || !t.PlainReceiver(owner)) return;
                object Read(IntPtr state)
                {
                    object value = t.SafeGetCSObj(state,1);
                    if (!owner.IsInstanceOfType(value))
                        throw new InvalidCastException("Invalid receiver for " + owner);
                    return value;
                }
                if (Writing)
                {
                    int ver = t.codecVersion;
                    var read = t.FieldReader<V>();
                    Accessor = state =>
                    {
                        if (ver != t.codecVersion)
                        {
                            ver = t.codecVersion;
                            read = t.FieldReader<V>();
                        }
                        field.SetValue(Read(state), read(state, 2));
                        return 0;
                    };
                }
                else
                {
                    int ver = t.codecVersion;
                    var write = t.Writer<V>();
                    Accessor = state =>
                    {
                        if (ver != t.codecVersion)
                        {
                            ver = t.codecVersion;
                            write = t.Writer<V>();
                        }
                        t.WriteField(state, write, (V)field.GetValue(Read(state)));
                        return 1;
                    };
                }
            }

            public bool Field(string name, bool writable)
            {
                if (Kind != Operation.Field || Name != name || (Writing && !writable)) return false;
                Found = true;
                return true;
            }
        }

        internal static LuaDLL.lua_CSFunction BindPrimitiveField(ObjectTranslator t, FieldInfo field, bool writing)
        {
            if (t == null || field == null || field.IsStatic || (writing && field.IsInitOnly)) return null;
            var owner = field.DeclaringType;
            if (owner == null || !t.PlainReceiver(owner)) return null;
            var q = new Lookup { Kind = Operation.Field, Owner = owner, Name = field.Name, Writing = writing, Translator = t, Member = field };
            var ft = field.FieldType;
            if (ft == typeof(int)) q.BindField<int>();
            else if (ft == typeof(float)) q.BindField<float>();
            else if (ft == typeof(double)) q.BindField<double>();
            else if (ft == typeof(bool)) q.BindField<bool>();
            return q.Accessor;
        }

        static readonly char[] Escaped = { '+', ',', '[', ']', '*', '&', '\\' };

        // Plain top-level types need no assembly-qualified generic arguments.
        // Keep the CLR formatter for all nontrivial metadata names.
        internal static string SimpleName(Type owner)
        {
            if (owner.IsNested || owner.IsGenericType || owner.HasElementType || owner.IsGenericParameter ||
                owner.GetType() != typeof(object).GetType()) return null;
            var name = owner.Name;
            if (name.IndexOfAny(Escaped) >= 0 || name.IndexOf('.') >= 0 ||
                (owner.Namespace != null && owner.Namespace.IndexOfAny(Escaped) >= 0)) return null;
            return name;
        }

        protected internal static string TypeKey(Type owner)
        {
            var name = SimpleName(owner);
            if (name == null) return owner.FullName;
            return string.IsNullOrEmpty(owner.Namespace) ? name : owner.Namespace + "." + name;
        }

        static T Bind<T>(MethodInfo method) where T : class =>
            Delegate.CreateDelegate(typeof(T), method, false) as T;

        protected static Invoke Function<R>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Func<R>>(m);
            if (f == null) return null;
            var write = t.Writer<R>();
            return (IntPtr s, in Inputs values) => { write(s, f()); return 1; };
        }

        protected static Invoke Function<A, R>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Func<A, R>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            var write = t.Writer<R>();
            return (IntPtr s, in Inputs values) => { write(s, f(values.First<A>(a, s))); return 1; };
        }

        protected static Invoke Function<A, B, R>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Func<A, B, R>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            var b = inputs.Reader<B>(2);
            var write = t.Writer<R>();
            return (IntPtr s, in Inputs values) => { write(s, f(values.First<A>(a, s), values.Read(b, s, 2))); return 1; };
        }

        protected static Invoke Function<A, B, C, R>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Func<A, B, C, R>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            var b = inputs.Reader<B>(2);
            var c = inputs.Reader<C>(3);
            var write = t.Writer<R>();
            return (IntPtr s, in Inputs values) => { write(s, f(values.First<A>(a, s), values.Read(b, s, 2), values.Read(c, s, 3))); return 1; };
        }

        protected static Invoke Function<A, B, C, D, R>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Func<A, B, C, D, R>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            var b = inputs.Reader<B>(2);
            var c = inputs.Reader<C>(3);
            var d = inputs.Reader<D>(4);
            var write = t.Writer<R>();
            return (IntPtr s, in Inputs values) => { write(s, f(values.First<A>(a, s), values.Read(b, s, 2), values.Read(c, s, 3), values.Read(d, s, 4))); return 1; };
        }

        protected static Invoke Procedure(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Action>(m);
            if (f == null) return null;
            return (IntPtr s, in Inputs values) => { f(); return 0; };
        }

        protected static Invoke Procedure<A>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Action<A>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            return (IntPtr s, in Inputs values) => { f(values.First<A>(a, s)); return 0; };
        }

        protected static Invoke Procedure<A, B>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Action<A, B>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            var b = inputs.Reader<B>(2);
            return (IntPtr s, in Inputs values) => { f(values.First<A>(a, s), values.Read(b, s, 2)); return 0; };
        }

        protected static Invoke Procedure<A, B, C>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Action<A, B, C>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            var b = inputs.Reader<B>(2);
            var c = inputs.Reader<C>(3);
            return (IntPtr s, in Inputs values) => { f(values.First<A>(a, s), values.Read(b, s, 2), values.Read(c, s, 3)); return 0; };
        }

        protected static Invoke Procedure<A, B, C, D>(ObjectTranslator t, MethodInfo m, OverloadMethodWrap inputs)
        {
            var f = Bind<Action<A, B, C, D>>(m);
            if (f == null) return null;
            var a = inputs.FirstReader<A>();
            var b = inputs.Reader<B>(2);
            var c = inputs.Reader<C>(3);
            var d = inputs.Reader<D>(4);
            return (IntPtr s, in Inputs values) => { f(values.First<A>(a, s), values.Read(b, s, 2), values.Read(c, s, 3), values.Read(d, s, 4)); return 0; };
        }

        internal static bool HasEvent(Type type,string name)
        {
            var q = new Lookup { Kind = Operation.EventName, Owner = type, Name = name };
            module?.Find(ref q);
            return q.Found;
        }

        internal static Type InstanceField(Type type,string name,bool writing)
        {
            var q = new Lookup { Kind = Operation.Field, Owner = type, Name = name, Writing = writing, Probe = true };
            module?.Find(ref q);
            return q.Result;
        }

        internal static bool SupportsAction(Type owner, Type argument)
        {
            var plan = new Lookup { Kind = Operation.Instance, Owner = owner, A = owner,
                B = argument, Result = typeof(void), Probe = true };
            module?.Find(ref plan);
            return plan.Found;
        }

        static partial void DeferAction(OverloadMethodWrap candidate, Factory factory, ref Invoke invoke);

        internal static Invoke Prepare(ObjectTranslator translator, MethodBase member, Type[] parameters, OverloadMethodWrap inputs)
        {
            if (member.IsConstructor)
            {
                if (parameters.Length != 3) { XZDiagnostics.Unsupported(); return null; }
                var request = new Lookup { Kind = Operation.Constructor, Owner = member.DeclaringType,
                    A = parameters[0], B = parameters[1],
                    C = parameters[2], Translator = translator };
                module?.Find(ref request);
                if (request.Constructor != null) { XZDiagnostics.BoundConstructor(); return request.Constructor; }
                XZDiagnostics.Missing();
                return null;
            }
            if (!(member is MethodInfo m) || !m.IsPublic || m.ContainsGenericParameters ||
                (!m.IsStatic && m.DeclaringType.IsValueType) || typeof(Delegate).IsAssignableFrom(m.DeclaringType))
            {
                XZDiagnostics.Unsupported();
                return null;
            }
            int offset = m.IsStatic ? 0 : 1;
            if (parameters.Length + offset > 4) { XZDiagnostics.Unsupported(); return null; }
            Type At(int i) => i < offset ? m.DeclaringType :
                i - offset < parameters.Length ? parameters[i - offset] : null;

            var plan = new Lookup { Kind = m.IsStatic ? Operation.Static : Operation.Instance,
                Owner = m.DeclaringType, A = At(0), B = At(1), C = At(2), D = At(3), Result = m.ReturnType };
            module?.Find(ref plan);
            Factory factory = plan.Factory;
            if (factory == null) { XZDiagnostics.Missing(); return null; }
            // Only capability probing is recoverable. Business exceptions are
            // propagated by MethodWrap.Call without re-entering reflection.
            Invoke deferred = null;
            DeferAction(inputs,factory,ref deferred);
            return deferred ?? BindFactory(factory,translator,m,inputs);
        }

        internal static Invoke BindFactory(Factory factory, ObjectTranslator translator, MethodInfo m,
                                           OverloadMethodWrap inputs)
        {
            try
            {
                var invoke = factory(translator,m,inputs);
                if (invoke != null) return invoke;
            }
            catch (ArgumentException) { }
            catch (NotSupportedException) { }
            XZDiagnostics.Unavailable();
            return null;
        }
    }
}
