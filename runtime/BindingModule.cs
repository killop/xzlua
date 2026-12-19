using System;
using System.Collections.Generic;
using System.Reflection;

namespace XLua
{
    // The generated assembly references Runtime. Runtime has no compile-time
    // reference to the project, including when the project uses Assembly-CSharp.
    [System.ComponentModel.EditorBrowsable(System.ComponentModel.EditorBrowsableState.Never)]
    public abstract partial class SignatureCalls
    {
        const string ModuleName = "XLua.XZLuaModule";
        public const int ProtocolVersion = 2;
        static readonly SignatureCalls module;

        protected abstract int Protocol { get; }
        protected virtual string ContentId => "manual";
        protected abstract void Find(ref Lookup request);
        protected abstract DelegateBridge NewBridge(int reference, LuaEnv env);
        protected abstract Dictionary<Type, IEnumerable<MethodInfo>> Extensions();
        protected abstract void Initialize(LuaEnv env, ObjectTranslator translator);
        protected abstract bool ArrayGet(Type type, IntPtr state, ObjectTranslator translator,
                                         object array, int index);
        protected abstract bool ArraySet(Type type, IntPtr state, ObjectTranslator translator,
                                         object array, int index, int value);

        // A single exact-name lookup per loaded assembly, once per domain.
        // No reliance on Unity callback order, Play Mode or a scene bootstrap.
        static SignatureCalls()
        {
            Type entry = null;
            foreach (var assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                if (assembly.IsDynamic) continue;
                var type = assembly.GetType(ModuleName, false);
                if (type == null) continue;
                if (entry != null)
                    throw new InvalidOperationException("Duplicate XZLua bindings in " +
                        entry.Assembly.FullName + " and " + assembly.FullName);
                entry = type;
            }
            // Editor scripts and the template engine can run before generation.
            if (entry == null) return;
            if (!(Activator.CreateInstance(entry) is SignatureCalls candidate) ||
                candidate.Protocol != ProtocolVersion)
                throw new InvalidOperationException("Incompatible XZLua binding protocol. Regenerate project bindings.");
            var extensions = candidate.Extensions();
            InternalGlobals.genTryArrayGetPtr = candidate.ArrayGet;
            InternalGlobals.genTryArraySetPtr = candidate.ArraySet;
            InternalGlobals.InstallGeneratedExtensions(extensions);
            module = candidate;
        }

        public static string ActiveId => module?.ContentId;
        internal static void InitializeEnvironment(LuaEnv env, ObjectTranslator translator)
        {
            if (module == null) return;
            translator.installingBuiltins = true;
            try { module.Initialize(env, translator); }
            finally { translator.installingBuiltins = false; }
        }
        internal static DelegateBridge CreateBridge(int reference, LuaEnv env) =>
            module == null ? new DelegateBridge(reference, env) : module.NewBridge(reference, env);
    }

    public partial class ObjectTranslator
    {
        // The generated module and xLua's generic lookup use the same instance.
        // Type ids and registry references never cross translator boundaries.
        ValueBindings values;
        [System.ComponentModel.EditorBrowsable(System.ComponentModel.EditorBrowsableState.Never)]
        public abstract partial class ValueBindings
        {
            protected readonly ObjectTranslator Owner;
            protected ValueBindings(ObjectTranslator owner) { Owner = owner; }
            protected static ValueBindings Installed(ObjectTranslator owner) => owner.values;
            protected void Publish()
            {
                if (Owner.values != null) throw new InvalidOperationException("Duplicate value bindings");
                Owner.values = this;
            }
            protected static int RegistryIndex => LuaIndexes.LUA_REGISTRYINDEX;
            protected object Cast(IntPtr state, int index, Type type) =>
                Owner.objectCasters.GetCaster(type)(state, index, null);
            protected bool IsTableLikeUserdata(IntPtr state, int index, Type type) =>
                Owner.MatchTableLikeUserdata(state, index, type);
            protected object FastGetCSObj(IntPtr state, int index) => Owner.FastGetCSObj(state, index);
        }
    }
}
