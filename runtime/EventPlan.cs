// Event lifetime adapted from the pinned Code Philosophy ZXLua event contract.
using System;
using System.Reflection;

namespace XLua
{
    public partial class ObjectTranslator
    {
        internal readonly LuaEventSubscriptions Events = new LuaEventSubscriptions();
    }

    // First convert the handler with ObjectCasters. Then invoke exactly one
    // accessor. Only a successful invocation publishes an ownership change.
    internal sealed partial class EventPlan
    {
        readonly LuaEventSubscriptions events;
        readonly RuntimeMethodHandle method;
        readonly RuntimeTypeHandle type;
        readonly Action<object, Delegate> add, remove;

        internal EventPlan(ObjectTranslator owner, MethodInfo attach, MethodInfo detach)
        {
            events = owner.Events;
            if (detach != null)
            {
                method = detach.MethodHandle;
                type = detach.DeclaringType.TypeHandle;
            }
            add = Bind(attach);
            remove = Bind(detach);
        }

        static Action<object, Delegate> Bind(MethodInfo accessor)
        {
            if (accessor == null) return null;
            var direct = SignatureCalls.EventAccessor(accessor);
            if (direct != null) return direct;
            return (owner, callback) => accessor.Invoke(owner, new object[] { callback });
        }

        internal void Apply(object owner, Delegate callback, bool attaching, bool composite,
            WeakReference publisher = null, WeakReference listener = null)
        {
            if (events.Closing) throw new InvalidOperationException("Lua environment is closing");
            var snapshot = attaching ? null : events.PrepareRemoval(owner, method, type, ref callback, composite);
            var invoke = attaching ? add : remove;
            invoke(owner, callback);
            events.Record(owner, method, type, callback, attaching, composite, snapshot, publisher, listener);
        }
    }

    internal static partial class SignatureCalls
    {
        static readonly System.Collections.Generic.Dictionary<(Type, Type), Func<MethodInfo, Action<object, Delegate>>> events =
            new System.Collections.Generic.Dictionary<(Type, Type), Func<MethodInfo, Action<object, Delegate>>>();

        static void Event<O,H>() where H: Delegate
        {
            events[(typeof(O), typeof(H))] = m =>
            {
                var call = Bind<Action<O,H>>(m);
                if (call == null) return null;
                return (o,h) => call((O)o, (H)h);
            };
        }

        internal static Action<object, Delegate> EventAccessor(MethodInfo m)
        {
            if (m.IsStatic || !m.IsPublic || !events.TryGetValue((m.DeclaringType, m.GetParameters()[0].ParameterType),
                out var bind)) return null;
            try { return bind(m); }
            catch (ArgumentException) { return null; }
            catch (NotSupportedException) { return null; }
        }
    }
}
