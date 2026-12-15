using System;
using System.Reflection;

namespace XLua
{
    // Open delegates keep the receiver on the Lua stack. No closed target is
    // retained by an execution plan and no argument array is used on this path.
    internal static partial class SignatureCalls
    {
        internal delegate int Invoke(IntPtr state);
        delegate Invoke Factory(ObjectTranslator translator, MethodInfo method);
        static partial void Resolve(Type r, Type a, Type b, Type c, ref Factory factory);

        static SignatureCalls() { Register(); }
        static partial void Register();

        static T Bind<T>(MethodInfo method) where T : class =>
            Delegate.CreateDelegate(typeof(T), method, false) as T;

        static Invoke Function<R>(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Func<R>>(m);
            if (f == null) return null;
            var write = t.Writer<R>();
            return s => { write(s, f()); return 1; };
        }

        static Invoke Function<A, R>(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Func<A, R>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var write = t.Writer<R>();
            return s => { write(s, f(a(s, 1))); return 1; };
        }

        static Invoke Function<A, B, R>(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Func<A, B, R>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            var write = t.Writer<R>();
            return s => { write(s, f(a(s, 1), b(s, 2))); return 1; };
        }

        static Invoke Function<A, B, C, R>(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Func<A, B, C, R>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            var c = t.Reader<C>();
            var write = t.Writer<R>();
            return s => { write(s, f(a(s, 1), b(s, 2), c(s, 3))); return 1; };
        }

        static Invoke Procedure(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Action>(m);
            if (f == null) return null;
            return s => { f(); return 0; };
        }

        static Invoke Procedure<A>(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Action<A>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            return s => { f(a(s, 1)); return 0; };
        }

        static Invoke Procedure<A, B>(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Action<A, B>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            return s => { f(a(s, 1), b(s, 2)); return 0; };
        }

        static Invoke Procedure<A, B, C>(ObjectTranslator t, MethodInfo m)
        {
            var f = Bind<Action<A, B, C>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            var c = t.Reader<C>();
            return s => { f(a(s, 1), b(s, 2), c(s, 3)); return 0; };
        }

        internal static Invoke Prepare(ObjectTranslator translator, MethodBase member, ParameterInfo[] parameters)
        {
            if (member.IsConstructor && parameters.Length == 3 &&
                constructors.TryGetValue((member.DeclaringType, parameters[0].ParameterType,
                    parameters[1].ParameterType, parameters[2].ParameterType), out var constructor))
                return constructor(translator);
            if (!(member is MethodInfo m) || !m.IsPublic || m.ContainsGenericParameters ||
                (!m.IsStatic && m.DeclaringType.IsValueType) || typeof(Delegate).IsAssignableFrom(m.DeclaringType))
                return null;
            int offset = m.IsStatic ? 0 : 1;
            if (parameters.Length + offset > 3) return null;
            Type At(int i) => i < offset ? m.DeclaringType :
                i - offset < parameters.Length ? parameters[i - offset].ParameterType : null;

            Factory factory = null;
            Resolve(m.ReturnType, At(0), At(1), At(2), ref factory);
            if (factory == null)
                return null;
            try { return factory(translator, m); }
            catch (ArgumentException) { return null; }
            catch (NotSupportedException) { return null; }
        }
    }
}
