using System;
using System.Collections.Generic;
using System.Reflection;

namespace XLua
{
    // Open delegates keep the receiver on the Lua stack. No closed target is
    // retained by an execution plan and no argument array is used on this path.
    internal static partial class SignatureCalls
    {
        internal delegate int Invoke(IntPtr state);
        delegate Invoke Factory(ObjectTranslator translator, MethodInfo method);
        static readonly Dictionary<(Type, Type, Type, Type), Factory> factories =
            new Dictionary<(Type, Type, Type, Type), Factory>();

        static SignatureCalls() { Register(); }
        static partial void Register();

        static T Bind<T>(MethodInfo method) where T : class =>
            Delegate.CreateDelegate(typeof(T), method, false) as T;

        static void Function<R>() => factories[(typeof(R), null, null, null)] = (t, m) =>
        {
            var f = Bind<Func<R>>(m);
            if (f == null) return null;
            var write = t.Writer<R>();
            return s => { write(s, f()); return 1; };
        };

        static void Function<A, R>() => factories[(typeof(R), typeof(A), null, null)] = (t, m) =>
        {
            var f = Bind<Func<A, R>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var write = t.Writer<R>();
            return s => { write(s, f(a(s, 1))); return 1; };
        };

        static void Function<A, B, R>() => factories[(typeof(R), typeof(A), typeof(B), null)] = (t, m) =>
        {
            var f = Bind<Func<A, B, R>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            var write = t.Writer<R>();
            return s => { write(s, f(a(s, 1), b(s, 2))); return 1; };
        };

        static void Function<A, B, C, R>() => factories[(typeof(R), typeof(A), typeof(B), typeof(C))] = (t, m) =>
        {
            var f = Bind<Func<A, B, C, R>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            var c = t.Reader<C>();
            var write = t.Writer<R>();
            return s => { write(s, f(a(s, 1), b(s, 2), c(s, 3))); return 1; };
        };

        static void Procedure() => factories[(typeof(void), null, null, null)] = (t, m) =>
        {
            var f = Bind<Action>(m);
            if (f == null) return null;
            return s => { f(); return 0; };
        };

        static void Procedure<A>() => factories[(typeof(void), typeof(A), null, null)] = (t, m) =>
        {
            var f = Bind<Action<A>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            return s => { f(a(s, 1)); return 0; };
        };

        static void Procedure<A, B>() => factories[(typeof(void), typeof(A), typeof(B), null)] = (t, m) =>
        {
            var f = Bind<Action<A, B>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            return s => { f(a(s, 1), b(s, 2)); return 0; };
        };

        static void Procedure<A, B, C>() => factories[(typeof(void), typeof(A), typeof(B), typeof(C))] = (t, m) =>
        {
            var f = Bind<Action<A, B, C>>(m);
            if (f == null) return null;
            var a = t.Reader<A>(!m.IsStatic);
            var b = t.Reader<B>();
            var c = t.Reader<C>();
            return s => { f(a(s, 1), b(s, 2), c(s, 3)); return 0; };
        };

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

            if (!factories.TryGetValue((m.ReturnType, At(0), At(1), At(2)), out var factory))
                return null;
            try { return factory(translator, m); }
            catch (ArgumentException) { return null; }
            catch (NotSupportedException) { return null; }
        }
    }
}
