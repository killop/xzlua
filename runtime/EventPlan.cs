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
        readonly MethodInfo attach, detach;
        Action<object, Delegate> add, remove;

        internal EventPlan(ObjectTranslator owner, MethodInfo attach, MethodInfo detach)
        {
            events = owner.Events;
            if (detach != null)
            {
                method = detach.MethodHandle;
                type = detach.DeclaringType.TypeHandle;
            }
            this.attach = attach;
            this.detach = detach;
        }

        static Action<object, Delegate> Bind(MethodInfo accessor)
        {
            if (accessor == null) throw new MissingMethodException("Missing event accessor");
            XZDiagnostics.BoundEvent();
            var direct = SignatureCalls.EventAccessor(accessor);
            if (direct != null) return direct;
            return (owner, callback) =>
            {
                var args = new object[] { callback };
                try { accessor.Invoke(owner,args); }
                catch (TargetInvocationException ex) when (ex.InnerException != null)
                {
                    System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(ex.InnerException).Throw();
                }
                finally { args[0] = null; }
            };
        }

        internal Type DeclaringType => detach?.DeclaringType;
        internal Type EffectiveDeclaringType(object owner)
        {
            if (detach == null) return null;
            if (owner == null || !detach.IsVirtual) return detach.DeclaringType;
            Type runtimeType = owner.GetType();
            if (runtimeType == detach.DeclaringType) return detach.DeclaringType;
            MethodInfo baseDef = detach.GetBaseDefinition();
            const BindingFlags flags = BindingFlags.DeclaredOnly | BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
            for (Type cur = runtimeType; cur != null && cur != detach.DeclaringType; cur = cur.BaseType)
            {
                var methods = cur.GetMethods(flags);
                for (int i = 0; i < methods.Length; ++i)
                {
                    var m = methods[i];
                    if (m.IsVirtual && m.Name == detach.Name && m.GetBaseDefinition() == baseDef)
                        return cur;
                }
            }
            return detach.DeclaringType;
        }
        internal string EventName =>
            detach != null && detach.Name.StartsWith("remove_", StringComparison.Ordinal)
                ? detach.Name.Substring(7) : null;
        internal bool Matches(EventPlan other) => ReferenceEquals(this,other) ||
            (method.Value == other.method.Value && type.Value == other.type.Value);

        // Both explicit removal and shutdown use the same open accessor.
        // Neither the publisher nor the listener is captured by the plan.
        internal void Remove(object owner, Delegate handler) =>
            (remove ?? (remove = Bind(detach)))(owner,handler);

        internal bool TryReadSource(object owner, Type handlerType, out Delegate chain)
        {
            chain = null;
            try
            {
                if (owner is ILuaEventSource source)
                {
                    string name = detach.Name;
                    if (name.StartsWith("remove_", StringComparison.Ordinal) &&
                        source.TryGetEventListeners(name.Substring(7), out chain) &&
                        (chain == null || chain.GetType() == handlerType))
                        return true;
                }
                return false;
            }
            catch (Exception)
            {
                // Observing a completed accessor must never replay it.
                return false;
            }
        }
        internal void Apply(object owner, Delegate callback, bool attaching, bool composite,
            WeakReference publisher = null, WeakReference listener = null)
        {
            if (events.Closing) throw new InvalidOperationException("Lua environment is closing");
            if (attaching)
            {
                var pending = events.BeginAdd(owner, this, callback, composite, publisher, listener);
                try
                {
                    (add ?? (add = Bind(attach)))(owner, callback);
                }
                catch
                {
                    events.AbortAdd(pending);
                    throw;
                }
                events.CommitAdd(pending);
                return;
            }
            var snapshot = events.PrepareRemoval(owner, this, ref callback, composite);
            Remove(owner, callback);
            events.Record(owner, this, callback, false, composite, snapshot, publisher, listener);
        }
    }

    public abstract partial class SignatureCalls
    {
        protected static Action<object, Delegate> BindEvent<O,H>(MethodInfo m) where H: Delegate
        {
            var call = Bind<Action<O,H>>(m);
            if (call == null) return null;
            return (o,h) => call((O)o, (H)h);
        }

        internal static Action<object, Delegate> EventAccessor(MethodInfo m)
        {
            if (m.IsStatic || !m.IsPublic) return null;
            var q = new Lookup { Kind=Operation.Event, Owner=m.DeclaringType,
                                 A=m.GetParameters()[0].ParameterType, Method=m };
            try
            {
                module?.Find(ref q);
                return q.Event;
            }
            catch (ArgumentException) { return null; }
            catch (NotSupportedException) { return null; }
        }
    }
}
