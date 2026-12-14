using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using Vector2 = UnityEngine.Vector2;
using Vector3 = UnityEngine.Vector3;

namespace XLua
{
    public static partial class XZDiagnostics
    {
        [DllImport("xlua")] public static extern ulong xzlua_layout_count(IntPtr state, int kind);
    }

    internal enum NativeSignature
    {
        None, TwoIntegers = 24, SameReceiver = 25, OneInteger = 26, StaticPair = 27, Vector = 28, Text = 33
    }

    public partial class OverloadMethodWrap
    {
        internal NativeSignature NativeShape()
        {
            if (direct == null || !(method is MethodInfo info) || info.IsSpecialName ||
                info.IsGenericMethod || info.IsAbstract || info.IsVirtual || info.DeclaringType.IsGenericType ||
                outPosArray.Length != 0 || targetType != info.DeclaringType)
                return NativeSignature.None;
            if (Scalar != null) return NativeSignature.StaticPair;
            if (info.IsStatic || targetType.IsValueType || typeof(UnityEngine.Object).IsAssignableFrom(targetType))
                return NativeSignature.None;
            if (inputTypes.Length == 1 && inputTypes[0] == typeof(Vector3) && info.ReturnType == typeof(Vector3))
                return NativeSignature.Vector;
            if (info.ReturnType != typeof(int)) return NativeSignature.None;
            if (inputTypes.Length == 1 && inputTypes[0] == typeof(string)) return NativeSignature.Text;
            if (inputTypes.Length == 1 && inputTypes[0] == targetType) return NativeSignature.SameReceiver;
            if (inputTypes.Length == 1 && inputTypes[0] == typeof(int)) return NativeSignature.OneInteger;
            if (inputTypes.Length == 2 && inputTypes[0] == typeof(int) && inputTypes[1] == typeof(int))
                return NativeSignature.TwoIntegers;
            return NativeSignature.None;
        }

        internal bool PublishCall(IntPtr state, int id)
        {
            var shape = NativeShape();
            if (shape == NativeSignature.None) return false;
            var handle = GCHandle.Alloc(method);
            try { return xzlua_learn(state,id,GCHandle.ToIntPtr(handle).ToInt32(),shape,FixedTop) != 0; }
            finally { handle.Free(); }
        }

        [DllImport("xlua")] static extern int xzlua_learn(IntPtr state, int slot, int handle, NativeSignature kind, int count);
    }

    public partial class MethodWrap
    {
        int observeSlot = -1;
        internal bool ObserveFirstCall(int slot)
        {
            foreach (var candidate in overloads)
            {
                var shape = candidate.NativeShape();
                if (shape == NativeSignature.None) continue;
                // Rank may depend on the value. For overloaded members only
                // learn an exact int32 winner. All other tags are reselected.
                if (overloads.Count > 1 && shape != NativeSignature.OneInteger) continue;
                observeSlot = slot;
                return true;
            }
            return false;
        }

        int ExecuteSelected(IntPtr state, OverloadMethodWrap selected)
        {
            int count = selected.Call(state);
            if (observeSlot >= 0 && (overloads.Count == 1 || selected.NativeShape() == NativeSignature.OneInteger)
                && selected.PublishCall(state,observeSlot))
                observeSlot = -1;
            return count;
        }
    }

    public partial class ObjectTranslator
    {
        // Numeric values match ZLuaElementKind. Only concrete closed layouts
        // whose public accessors were already registered may enter a native IC.
        enum Element { None, Int, Long, Bool, Float, Double, Vector2, Vector3, Text }

        [DllImport("xlua")] static extern IntPtr xzlua_layout(IntPtr state, int typeHandle, int mt, int cls);
        [DllImport("xlua")] static extern void xzlua_field(IntPtr plan, string name, string field, Element element, int shared, int writable);
        [DllImport("xlua")] static extern void xzlua_publish_class(IntPtr state, IntPtr plan, int methods);
        [DllImport("xlua")] static extern void xzlua_index(IntPtr plan, Element element, int list, int tag);
        [DllImport("xlua")] static extern void xzlua_attach(IntPtr state, IntPtr plan, int handle, int key);
        [DllImport("xlua")] static extern void xzlua_detach(IntPtr state, int index, int finalizing);
        [DllImport("xlua")] static extern void xzlua_vector_class(IntPtr state, int cls, int dimensions);
        [DllImport("xlua")] static extern int xzlua_vector_tag(IntPtr state, int reference, int dimensions);
        [DllImport("xlua")] static extern int xzlua_write_vector(IntPtr state, int index, int tag, float x, float y, float z);
        [DllImport("xlua")] static extern int xzlua_read_vector(IntPtr state, int index, int dimensions, out float x, out float y, out float z);

        // Offsets come from the generated CopyByValue serializer. They are
        // unrelated to the CLR layout, including padding or explicit offsets.
        readonly Dictionary<(Type,string),(int offset,int size)> packedFields =
            new Dictionary<(Type,string),(int,int)>();
        [DllImport("xlua",EntryPoint="xzlua_wrap_pool_gc")]
        internal static extern void WrapPoolFinalizer(IntPtr state);
        [DllImport("xlua")]
        static extern void xzlua_packed_getter(IntPtr state, int mt, int offset, int size, Element kind);

        void RegisterPacked(Type type, string name, int offset, int size)
        {
            packedFields[(type,name)] = (offset,size);
        }

        internal void BindPackedField(IntPtr state, int mt, Type type, FieldInfo field)
        {
            if (!packedFields.TryGetValue((type,field.Name),out var f) || !SignatureCalls.HasField(field))
                return;
            xzlua_packed_getter(state,mt,f.offset,f.size,ElementOf(field.FieldType));
        }

        static Element ElementOf(Type type)
        {
            if (type == typeof(int)) return Element.Int;
            if (type == typeof(long)) return Element.Long;
            if (type == typeof(bool)) return Element.Bool;
            if (type == typeof(float)) return Element.Float;
            if (type == typeof(double)) return Element.Double;
            if (type == typeof(string)) return Element.Text;
#if !XZLUA_BOXED_VECTORS
            if (type == typeof(Vector2)) return Element.Vector2;
            if (type == typeof(Vector3)) return Element.Vector3;
#endif
            return Element.None;
        }

        // Vector tags and metatable references are local to the owning LuaEnv.
        int vector2Tag, vector3Tag;
        int VectorTag(IntPtr state, int reference, int dimensions)
        {
            ref int tag = ref (dimensions == 3 ? ref vector3Tag : ref vector2Tag);
            if (tag == 0) tag = xzlua_vector_tag(state,reference,dimensions);
            return tag;
        }

        bool WriteVector(IntPtr state, int index, int reference, Vector3 value, int dimensions)
        {
#if XZLUA_BOXED_VECTORS
            return false;
#else
            int tag = VectorTag(state,reference,dimensions);
            return tag != 0 && xzlua_write_vector(state,index,tag,value.x,value.y,value.z) != 0;
#endif
        }

        internal static void RetireLayout(IntPtr state, int index, bool finalizing)
        {
            xzlua_detach(state,index,finalizing ? 1 : 0);
        }

#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
        readonly Dictionary<Type,IntPtr> layouts = new Dictionary<Type,IntPtr>();

        // Keep the exact CLR string strongly reachable for every borrowed
        // pointer in this environment. Lua strings are weak-swept by luaS_clearcache.
        readonly string[] texts = new string[64];
        [DllImport("xlua")] static extern int xzlua_keep_text(IntPtr state, int handle);
        partial void ObserveField<T>(IntPtr state,T value)
        {
            if (typeof(T)!=typeof(string) || !allowNativeCalls) return;
            string text=value as string;
            if (text==null || text.Length>40) return;
            var handle=GCHandle.Alloc(text);
            try
            {
                int slot=xzlua_keep_text(state,GCHandle.ToIntPtr(handle).ToInt32());
                if (slot>=0) texts[slot]=text;
            }
            finally { handle.Free(); }
        }

        IntPtr NewLayout(IntPtr state, Type type, int mt, int cls)
        {
            if (!allowNativeCalls) return IntPtr.Zero;
            if (layouts.TryGetValue(type,out var existing)) return existing;
            var handle = GCHandle.Alloc(type);
            try
            {
                var plan = xzlua_layout(state,GCHandle.ToIntPtr(handle).ToInt32(),mt,cls);
                layouts.Add(type,plan);
                return plan;
            }
            finally { handle.Free(); }
        }

        static bool Eligible(Type type) => type.IsClass && !typeof(UnityEngine.Object).IsAssignableFrom(type)
            && !typeof(Delegate).IsAssignableFrom(type) && !type.ContainsGenericParameters;

        void IndexLayout(IntPtr state, IntPtr plan, Type element, bool list)
        {
            Element kind = ElementOf(element);
            if (plan == IntPtr.Zero || kind == Element.None) return;
            int tag = 0;
            if (kind == Element.Vector2 || kind == Element.Vector3)
            {
                if (!HasCustomOp(element)) return;
                tag = VectorTag(state,GetTypeId(state,element),kind == Element.Vector3 ? 3 : 2);
                if (tag == 0) return;
            }
            xzlua_index(plan,kind,list ? 1 : 0,tag);
        }
#endif
        internal void LayoutField(IntPtr state, Type type, int mt, int cls, string name, FieldInfo field,
                                  bool writable)
        {
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            if (!Eligible(type) || field == null || field.DeclaringType != type ||
                field.IsLiteral || field.IsDefined(typeof(ThreadStaticAttribute),false) ||
                (field.IsPublic && !SignatureCalls.HasField(field))) return;
            var element = ElementOf(field.FieldType);
            if (element == Element.None || (element == Element.Text && (!field.IsPublic || field.IsStatic) ||
                (element == Element.Vector2 || element == Element.Vector3) && !HasCustomOp(field.FieldType))) return;
            var plan = NewLayout(state,type,mt,cls);
            if (plan != IntPtr.Zero)
                xzlua_field(plan,name,field.Name,element,field.IsStatic ? 1 : 0,
                            writable && !field.IsInitOnly ? 1 : 0);
#endif
        }

        internal void LayoutProperty(IntPtr state, Type type, int mt, int cls, string name, MethodInfo getter)
        {
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            if (!Eligible(type) || getter.IsVirtual || !getter.IsPublic || getter.IsStatic ||
                !getter.IsDefined(typeof(CompilerGeneratedAttribute),false)) return;
            var flags = BindingFlags.DeclaredOnly | BindingFlags.Instance;
            var backing = type.GetField("<"+name+">k__BackingField",flags | BindingFlags.NonPublic);
            if (backing == null || backing.FieldType != getter.ReturnType ||
                !backing.IsDefined(typeof(CompilerGeneratedAttribute),false)) return;
            var setter = type.GetProperty(name,flags | BindingFlags.Public)?.GetSetMethod();
            LayoutField(state,type,mt,cls,name,backing,setter != null && !setter.IsVirtual &&
                        setter.IsDefined(typeof(CompilerGeneratedAttribute),false));
#endif
        }

        internal void FinishLayout(IntPtr state, Type type, int mt, int cls, int methods, bool indexed)
        {
            var kind = ElementOf(type);
            if (kind == Element.Vector2 || kind == Element.Vector3)
                xzlua_vector_class(state,cls,kind == Element.Vector3 ? 3 : 2);
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            if (Eligible(type) && !type.Assembly.Equals(typeof(string).Assembly))
                NewLayout(state,type,mt,cls);
            if (layouts.TryGetValue(type,out var pending) && pending != IntPtr.Zero) xzlua_publish_class(state,pending,methods);
            if (indexed && type.IsGenericType && type.GetGenericTypeDefinition() == typeof(List<>))
                IndexLayout(state,NewLayout(state,type,mt,cls),type.GetGenericArguments()[0],true);
#endif
        }

        void PublishLayout(IntPtr state, object value, int key)
        {
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            var type = value.GetType();
            if (!layouts.TryGetValue(type,out var plan))
            {
                if (!type.IsArray || type.GetArrayRank()!=1 || type != type.GetElementType().MakeArrayType()) return;
                plan = NewLayout(state,type,0,0);
                IndexLayout(state,plan,type.GetElementType(),false);
            }
            if (plan == IntPtr.Zero) return;
            var handle = GCHandle.Alloc(value);
            try { xzlua_attach(state,plan,GCHandle.ToIntPtr(handle).ToInt32(),key); }
            finally { handle.Free(); }
#endif
        }
    }
}
