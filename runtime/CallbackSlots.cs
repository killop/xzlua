using System;
using System.Collections.Generic;
using System.Reflection;
using Lua = XLua.LuaDLL.Lua;
using LuaCSFunction = XLua.LuaDLL.lua_CSFunction;

namespace XLua
{
    public partial class MethodWrap
    {
        internal Func<IntPtr,int> defaultConstruct;

        // The existing no-argument constructor branch already owns the
        // one-slot check, exception boundary and argument mismatch fallback.
        internal void BindEmptyConstructor(ObjectTranslator owner)
        {
            if (rest != null || !(first is ConstructorInfo ctor) || ctor.GetParameters().Length != 0)
                return;
            defaultConstruct = state =>
            {
                XZDiagnostics.Selected(false);
                owner.PushAny(state,ctor.Invoke(Array.Empty<object>()));
                return 1;
            };
        }
    }

    // Keep a Lua closure's identity (including its native slot) independent
    // of when the environment first needs a managed invocation plan.
    public partial class ObjectTranslator
    {
        enum Role : byte { Ready, Declare, Named, NamedStatic, Method, Group, Property, Getter, Setter, NamedEvent, Event, Constructor, EmptyConstructor, Binding }

        readonly struct Slot
        {
            internal readonly object Value;
            internal readonly int Name;
            internal readonly Role Kind;
            internal Slot(Role kind, object value, int name = 0) { Kind = kind; Value = value; Name = name; }
        }

        // Only overloads need a candidate list. Registration owns the list
        // until publication, after which the declaration is read-only.
        internal sealed class MethodSet
        {
            internal readonly MethodInfo First;
            internal readonly List<MemberInfo> Overloads;
            internal MethodSet(MethodInfo first, List<MemberInfo> overloads = null)
            {
                First = first;
                Overloads = overloads;
            }

            internal MethodSet With(MethodInfo next)
            {
                var items = Overloads ?? new List<MemberInfo>(2) { First };
                items.Add(next);
                return new MethodSet(First,items);
            }
        }

        sealed class Group
        {
            internal readonly Type Owner;
            internal readonly MethodSet Members;
            internal Group(Type owner, MethodSet members) { Owner = owner; Members = members; }
        }

        // The Lua-visible index never changes. Grow in small pages instead
        // of copying every declaration at each list capacity boundary.
        sealed class CallbackDirectory : System.Collections.IEnumerable
        {
            const int Shift = 8;
            const int Size = 1 << Shift;
            object[][] values = new object[4][];
            int[][] names = new int[4][];
            byte[][] kinds = new byte[4][];
            internal int Count { get; private set; }

            internal void Add(Slot slot)
            {
                if ((Count & (Size-1)) == 0)
                {
                    int page = Count >> Shift;
                    if (page == values.Length)
                    {
                        Array.Resize(ref values,page*2);
                        Array.Resize(ref names,page*2);
                        Array.Resize(ref kinds,page*2);
                    }
                    values[page] = new object[Size];
                    names[page] = new int[Size];
                    kinds[page] = new byte[Size];
                }
                this[Count] = slot;
                ++Count;
            }

            public System.Collections.IEnumerator GetEnumerator()
            {
                var list = new object[Count];
                for (int i=0; i<Count; ++i) list[i] = this[i];
                return list.GetEnumerator();
            }

            internal Slot this[int index]
            {
                get
                {
                    int p = index >> Shift, s = index & (Size-1);
                    return new Slot((Role)kinds[p][s],values[p][s],names[p][s]);
                }
                set
                {
                    int p = index >> Shift, s = index & (Size-1);
                    kinds[p][s] = (byte)value.Kind;
                    values[p][s] = value.Value;
                    names[p][s] = value.Name;
                }
            }
        }

        CallbackDirectory fix_cs_functions = new CallbackDirectory();

        // A slot needs just one managed reference. Intern metadata names
        // within the environment, leaving the concrete Type in each slot.
        Dictionary<string,int> nameIds;
        List<string> names;
        int NameId(string name)
        {
            if (nameIds == null)
            {
                names = new List<string>();
                nameIds = new Dictionary<string,int>(StringComparer.Ordinal);
            }
            if (!nameIds.TryGetValue(name,out var index))
            {
                index = names.Count;
                names.Add(name);
                nameIds.Add(name,index);
            }
            return index;
        }

        int Reserve(IntPtr state, Role kind, object value, int name = 0)
        {
            int index = fix_cs_functions.Count;
            // Commit the slot BEFORE PushSlot so a Lua GC finalizer re-entering
            // C# during closure creation can never observe a stale Count or shift slots.
            fix_cs_functions.Add(new Slot(kind,value,name));
            PushSlot(state,index);
            return index;
        }

        internal int ReserveMethodSlot(IntPtr state, MethodWrap method)
        {
            int index = Reserve(state,Role.Ready,(LuaCSFunction)method.Call);
            if (!method.IsIndexer) RegisterScalar(state,index,method);
            return index;
        }

        internal string[] recentNames;
        int recentNameTable;
        List<string[]> declarationNames;
        partial void EnableDelay(ref bool enabled);
        partial void InstallNames(IntPtr state,int methods,int count);

        internal bool CanDelayNames()
        {
            bool enabled = false;
            EnableDelay(ref enabled);
            return enabled;
        }

        // Share only the immutable name -> ordinal map. Each type still
        // owns its concrete receiver, published set and method closures.
        internal void PublishNames(IntPtr state,int methods,Type owner,string[] names)
        {
            if (ReferenceEquals(recentNames,names))
                Lua.lua_getref(state,recentNameTable);
            else
            {
                Lua.lua_createtable(state,0,names.Length);
                for (int i=0; i<names.Length; ++i)
                {
                    Lua.xlua_pushasciistring(state,names[i]);
                    Lua.xlua_pushinteger(state,i);
                    Lua.lua_rawset(state,-3);
                }
                Lua.lua_pushvalue(state,-1);
                if (recentNameTable == 0) recentNameTable = Lua.luaL_ref(state);
                else Lua.xlua_rawseti(state,LuaIndexes.LUA_REGISTRYINDEX,recentNameTable);
                recentNames = names;
                if (declarationNames == null) declarationNames = new List<string[]>();
                declarationNames.Add(names);
            }
            // A type with many methods initially needs just one resolver.
            // The resolver owns the order, so a Lua index can never select
            // a callback belonging to another type or environment.
            Reserve(state,Role.Declare,owner,declarationNames.Count - 1);
            InstallNames(state,methods,names.Length);
        }

        internal void PushMethodGroup(IntPtr state, Type owner, string name, bool isStatic, MethodSet members)
        {
            // Extensions need the target type even when there is only one candidate.
            int index = members == null || members.First == null
                ? Reserve(state,isStatic ? Role.NamedStatic : Role.Named,owner,NameId(name))
                : members.Overloads == null && members.First.DeclaringType == owner
                ? Reserve(state,Role.Method,members.First)
                : Reserve(state,Role.Group,new Group(owner,members));
            RegisterScalar(state,index,null);
        }

        internal void PushProperty(IntPtr state, MethodInfo method)
        {
            int index = Reserve(state,Role.Property,method);
            RegisterScalar(state,index,null);
        }

        internal void PushField(IntPtr state, FieldInfo field, bool writing) =>
            Reserve(state,writing ? Role.Setter : Role.Getter,field);

        internal void PushEvent(IntPtr state, EventInfo evt, bool isStatic)
        {
            int index = Reserve(state,Role.Event,evt);
            RegisterEvent(state,index,isStatic ? 0 : 1);
        }

        internal void PushDeclaredField(IntPtr state, Type owner, string name, bool writing) =>
            Reserve(state,writing ? Role.Setter : Role.Getter,owner,NameId(name));

        internal void PushDeclaredEvent(IntPtr state, Type owner, string name)
        {
            int index = Reserve(state,Role.NamedEvent,owner,NameId(name));
            RegisterEvent(state,index,1);
        }

        internal void PushConstructor(IntPtr state, Type owner, bool single)
        {
            if (typeof(Delegate).IsAssignableFrom(owner))
            {
                PushFixCSFunction(state,metaFunctions.DelegateCtor);
                return;
            }
            int index = Reserve(state,single ? Role.EmptyConstructor : Role.Constructor,owner);
            RegisterScalar(state,index,null);
        }

        partial void RegisterEvent(IntPtr state, int index, int offset);
        partial void AttachSlot(int index, MethodWrap method);

        internal LuaCSFunction GetFixCSFunction(int index)
        {
            var slot = fix_cs_functions[index];
            return slot.Kind == Role.Ready ? (LuaCSFunction)slot.Value : BindSlot(index,slot);
        }

        partial void TryNamedAction(IntPtr state,int index,Type type,string name,int top,ref bool invoked);

        internal int InvokeSlot(IntPtr state,int index,int top)
        {
            var slot = fix_cs_functions[index];
            return slot.Kind == Role.Ready
                ? Dispatch((LuaCSFunction)slot.Value,state,top)
                : Activate(state,index,top,slot);
        }

        static int Dispatch(LuaCSFunction callback,IntPtr state,int top) =>
            callback.Target is MethodWrap method ? method.CallFast(state,top) : callback(state);

        // Binding can reenter Lua and mutate the directory. Work on a copy
        // until the slot has a stable callback, including after an exception.
        int Activate(IntPtr state,int index,int top,Slot slot)
        {
            if (slot.Kind == Role.Declare)
            {
                var group = declarationNames[slot.Name];
                int ordinal = Lua.xlua_tointeger(state,1);
                if (top != 1 || (uint)ordinal >= (uint)group.Length) return 0;
                PushMethodGroup(state,(Type)slot.Value,group[ordinal],false,default);
                return 1;
            }
            if (slot.Kind == Role.EmptyConstructor && top == 1)
            {
                try
                {
                    XZDiagnostics.Selected(false);
                    PushAny(state,Activator.CreateInstance((Type)slot.Value));
                    return 1;
                }
                catch (Exception ex)
                {
                    XZDiagnostics.FailedCall();
                    var error = ex is TargetInvocationException && ex.InnerException != null ? ex.InnerException : ex;
                    return Lua.luaL_error(state,"c# exception:" + error.Message + ",stack:" + error.StackTrace);
                }
            }
            if (slot.Kind == Role.Named)
            {
                bool invoked = false;
                try { TryNamedAction(state,index,(Type)slot.Value,names[slot.Name],top,ref invoked); }
                catch (Exception ex)
                {
                    XZDiagnostics.FailedCall();
                    return Lua.luaL_error(state,"c# exception:" + ex.Message + ",stack:" + ex.StackTrace);
                }
                if (invoked) return 0;
            }
            return Dispatch(BindSlot(index,slot),state,top);
        }

        LuaCSFunction BindSlot(int index, Slot slot)
        {
            if (slot.Kind == Role.Binding) throw new InvalidOperationException("Recursive callback binding");
            fix_cs_functions[index] = new Slot(Role.Binding,null);
            try
            {
                var callback = Resolve(slot);
                if (callback.Target is MethodWrap method) AttachSlot(index,method);
                // Publish before invoking user code. Never retry a failed invocation.
                fix_cs_functions[index] = new Slot(Role.Ready,callback);
                return callback;
            }
            catch
            {
                fix_cs_functions[index] = slot;
                throw;
            }
        }

        LuaCSFunction Resolve(Slot slot)
        {
            switch (slot.Kind)
            {
                case Role.Named:
                case Role.NamedStatic:
                case Role.Method:
                case Role.Property:
                    var method = slot.Value as MethodInfo;
                    if (method == null)
                    {
                        var owner = (Type)slot.Value;
                        var flags = BindingFlags.DeclaredOnly | BindingFlags.Public |
                            (slot.Kind == Role.NamedStatic ? BindingFlags.Static : BindingFlags.Instance);
                        var memberName = names[slot.Name];
                        method = owner.GetMethod(memberName,flags) ?? throw new MissingMethodException(owner.FullName,memberName);
                        XZDiagnostics.ResolvedName();
                    }
                    string name = slot.Kind == Role.Property ? method.Name.Substring(4) : method.Name;
                    return methodWrapsCache._GenMethodWrap(method.DeclaringType,name,new[] { method }).Call;
                case Role.Group:
                    var group = (Group)slot.Value;
                    var set = group.Members;
                    IEnumerable<MemberInfo> methods = set.Overloads;
                    return methodWrapsCache._GenMethodWrap(group.Owner,set.First.Name,
                        methods ?? new[] { set.First }).Call;
                case Role.Getter:
                case Role.Setter:
                    var field = slot.Value as FieldInfo ?? ((Type)slot.Value).GetField(names[slot.Name],
                        BindingFlags.Instance | BindingFlags.Public | BindingFlags.DeclaredOnly);
                    if (field == null) throw new MissingFieldException(((Type)slot.Value).FullName,names[slot.Name]);
                    return slot.Kind == Role.Getter ? Utils.genFieldGetter(field.DeclaringType,field,this)
                                                   : Utils.genFieldSetter(field.DeclaringType,field,this);
                case Role.NamedEvent:
                    return methodWrapsCache.GetEventWrap((Type)slot.Value,names[slot.Name]);
                case Role.Event:
                    var evt = (EventInfo)slot.Value;
                    return methodWrapsCache.GetEventWrap(evt.DeclaringType,evt.Name);
                case Role.EmptyConstructor:
                case Role.Constructor:
                    return Constructor((Type)slot.Value);
                default: throw new InvalidOperationException("Invalid callback declaration");
            }
        }

        LuaCSFunction Constructor(Type owner)
        {
            var call = methodWrapsCache.GetConstructorWrap(owner);
            if (call == null) return state => Lua.luaL_error(state,"No constructor for " + owner);
            if (owner.IsClass && call.Target is MethodWrap wrap)
                wrap.BindEmptyConstructor(this);
            return call;
        }

        // Only after lua_close has run all finalizers. A failed Dispose must
        // leave the live state's callbacks, object handles and aliases intact.
        internal void ReleaseBindings()
        {
            // Detach native Lua state handles FIRST because lua_close(L) has
            // already freed the native lua_State* and its XZLayouts store.
            ShutdownNativeStorage();
            fix_cs_functions = null;
            aliasSlots = null;
            metadataNameKeys = null;
            metadataNameValues = null;
            metadataNameCount = 0;
            recentNames = null;
            declarationNames = null;
            nameIds = null;
            names = null;
            methodWrapsCache = null;
            lastInput = default;
            objectCheckers = null;
            objectCasters = null;
            values = null;
            registrations = null;
            typeMap = null;
            objects.Clear();
            reverseMap.Clear();
            enumMap.Clear();
        }
    }
}
