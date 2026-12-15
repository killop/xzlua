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
        None, TwoIntegers = 24, SameReceiver = 25, OneInteger = 26, StaticPair = 27, Vector = 28, Text = 33,
        // These signatures retain a real Lua C frame for reentry or allocation.
        Notify = 64, IntOut, GetVector, SetVector, ConstructRecord, CombineRecords, TransformRecord,
        TextInteger = 73
    }

    public partial class OverloadMethodWrap
    {
        internal NativeSignature Shape { get; private set; }
        IntPtr record;

        internal NativeSignature PrepareShape(IntPtr state)
        {
            Shape = NativeShape();
            if (Shape == NativeSignature.TransformRecord || Shape == NativeSignature.CombineRecords ||
                Shape == NativeSignature.ConstructRecord)
            {
                record = translator.Record(state,Shape == NativeSignature.TransformRecord ? inputTypes[0] : targetType);
                if (record == IntPtr.Zero) Shape = NativeSignature.None;
            }
            else if (!ObjectTranslator.InlineVectors &&
                (Shape == NativeSignature.GetVector || Shape == NativeSignature.SetVector))
            {
                record = translator.Record(state,typeof(Vector3));
                if (record == IntPtr.Zero) Shape = NativeSignature.None;
            }
            return Shape;
        }

        NativeSignature NativeShape()
        {
            if (direct == null || targetType != method.DeclaringType || targetType.IsGenericTypeDefinition)
                return NativeSignature.None;
            if (method.IsConstructor && inputTypes.Length == 3 && inputTypes[0] == typeof(float) &&
                inputTypes[1] == typeof(float) && inputTypes[2] == typeof(float) && translator.IsRecord(targetType))
                return NativeSignature.ConstructRecord;
            if (!(method is MethodInfo info) || info.IsGenericMethod || info.IsAbstract)
                return NativeSignature.None;
#if !XZLUA_FRESH_STRINGS
            // Use the selected closed accessor, never dictionary storage.
            if (targetType == typeof(Dictionary<string,int>) && info.IsSpecialName &&
                !info.IsStatic && info.IsPublic && (!info.IsVirtual || info.IsFinal) &&
                inputTypes.Length >= 1 && inputTypes[0] == typeof(string))
            {
                if (info.Name == "get_Item" && info.ReturnType == typeof(int) && inputTypes.Length == 1)
                    return NativeSignature.Text;
                if (info.Name == "set_Item" && info.ReturnType == typeof(void) &&
                    inputTypes.Length == 2 && inputTypes[1] == typeof(int))
                    return NativeSignature.TextInteger;
            }
#endif
            if (info.IsVirtual || targetType.IsGenericType) return NativeSignature.None;
            if (outPosArray.Length != 0)
            {
                // Prepare already requires a pure trailing output with no Lua slot.
                if (!info.IsStatic && !targetType.IsValueType && inputTypes.Length == 1 &&
                    inputTypes[0] == typeof(int) && info.ReturnType == typeof(int) &&
                    info.GetParameters()[1].ParameterType == typeof(int).MakeByRefType())
                    return NativeSignature.IntOut;
                return NativeSignature.None;
            }
            if (info.IsStatic && inputTypes.Length == 2 && inputTypes[0] == targetType &&
                inputTypes[1] == targetType && info.ReturnType == targetType && translator.IsRecord(targetType))
                return NativeSignature.CombineRecords;
#if !XZLUA_BOXED_VECTORS
            if (targetType == typeof(UnityEngine.Transform) && info.IsSpecialName && !info.IsStatic)
            {
                if (inputTypes.Length == 0 && info.ReturnType == typeof(Vector3)) return NativeSignature.GetVector;
                if (inputTypes.Length == 1 && inputTypes[0] == typeof(Vector3) && info.ReturnType == typeof(void))
                    return NativeSignature.SetVector;
            }
#endif
            if (info.IsSpecialName) return NativeSignature.None;
            if (Scalar != null) return NativeSignature.StaticPair;
            if (info.IsStatic || targetType.IsValueType || typeof(UnityEngine.Object).IsAssignableFrom(targetType))
                return NativeSignature.None;
            if (ObjectTranslator.InlineVectors && inputTypes.Length == 1 && inputTypes[0] == typeof(Vector3) && info.ReturnType == typeof(Vector3))
                return NativeSignature.Vector;
            if (inputTypes.Length == 1 && info.ReturnType == inputTypes[0] && translator.IsRecord(inputTypes[0]))
                return NativeSignature.TransformRecord;
            if (inputTypes.Length == 1 && inputTypes[0] == typeof(int) && info.ReturnType == typeof(void))
                return NativeSignature.Notify;
            if (info.ReturnType != typeof(int)) return NativeSignature.None;
#if !XZLUA_FRESH_STRINGS
            if (inputTypes.Length == 1 && inputTypes[0] == typeof(string)) return NativeSignature.Text;
#endif
            if (inputTypes.Length == 1 && inputTypes[0] == targetType) return NativeSignature.SameReceiver;
            if (inputTypes.Length == 1 && inputTypes[0] == typeof(int)) return NativeSignature.OneInteger;
            if (inputTypes.Length == 2 && inputTypes[0] == typeof(int) && inputTypes[1] == typeof(int))
                return NativeSignature.TwoIntegers;
            return NativeSignature.None;
        }

        internal bool PublishCall(IntPtr state, int id)
        {
            if (Shape == NativeSignature.None) return false;
            var handle = GCHandle.Alloc(method);
            try { return xzlua_learn(state,id,GCHandle.ToIntPtr(handle).ToInt32(),Shape,FixedTop,record) != 0; }
            finally { handle.Free(); }
        }

        [DllImport("xlua")] static extern int xzlua_learn(IntPtr state, int slot, int handle, NativeSignature kind, int count, IntPtr record);
    }

    public partial class MethodWrap
    {
        internal Func<IntPtr,int> defaultConstruct;
        int observeSlot = -1;
        int registeredSlot = -1;
        bool nativeAllowed;
        bool splitByTag;
        OverloadMethodWrap published;

        internal bool RegisterSlot(IntPtr state, int slot, bool native)
        {
            registeredSlot = slot;
            nativeAllowed = native;
            return pending == null && UseScalar(state);
        }

        partial void OnPrepared(IntPtr state)
        {
            if (registeredSlot >= 0 && UseScalar(state))
                ObjectTranslator.EnableScalar(state,registeredSlot);
        }

        bool UseScalar(IntPtr state)
        {
            if (nativeAllowed && ObserveFirstCall(state,registeredSlot)) return false;
            return Scalar != null;
        }

        bool ObserveFirstCall(IntPtr state, int slot)
        {
            foreach (var candidate in overloads) candidate.PrepareShape(state);
            // Both exact winners are learned independently, after their first
            // successful invocation. Nil and non-Int32 numbers still use Select.
            splitByTag = overloads.Count == 2 &&
                ((overloads[0].Shape == NativeSignature.Text && overloads[1].Shape == NativeSignature.OneInteger) ||
                 (overloads[1].Shape == NativeSignature.Text && overloads[0].Shape == NativeSignature.OneInteger));
            foreach (var candidate in overloads)
            {
                if (!CanPublish(candidate)) continue;
                observeSlot = slot;
                return true;
            }
            return false;
        }

        // Distinct fixed arities cannot compete. A variable arity or another
        // candidate of the same size requires the original ranking, except
        // for the already validated exact Int32 winner.
        bool CanPublish(OverloadMethodWrap selected)
        {
            if (selected.Shape == NativeSignature.None) return false;
            if (overloads.Count == 1 || splitByTag || selected.Shape == NativeSignature.OneInteger) return true;
            foreach (var other in overloads)
                if (other != selected && (other.FixedTop < 0 || other.FixedTop == selected.FixedTop))
                    return false;
            return true;
        }

        int ExecuteSelected(IntPtr state, OverloadMethodWrap selected)
        {
            int count = selected.Call(state);
            if (observeSlot >= 0 && selected != published && CanPublish(selected)
                && selected.PublishCall(state,observeSlot))
            {
                if (!splitByTag || published != null) observeSlot = -1;
                published = selected;
            }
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
        [DllImport("xlua")] static extern void xzlua_index_plan(IntPtr plan, Element element, int list, int tag, IntPtr record);
        [DllImport("xlua")] static extern int xzlua_inline_vectors();
        internal static readonly bool InlineVectors = xzlua_inline_vectors() != 0;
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
        static extern IntPtr xzlua_packed_buffer(IntPtr state, int index, int reference, int size);
        [DllImport("xlua")]
        static extern void xzlua_packed_accessor(IntPtr state, int mt, int offset, int size, Element kind, int write);

        void RegisterPacked(Type type, string name, int offset, int size)
        {
            if (InlineVectors && type == typeof(Vector3)) return;
            packedFields[(type,name)] = (offset,size);
        }

        internal void BindPackedField(IntPtr state, int mt, Type type, FieldInfo field, bool writing)
        {
            if (field.IsStatic || !field.IsPublic || (writing && field.IsInitOnly) ||
                !packedFields.TryGetValue((type,field.Name),out var f) || !SignatureCalls.HasField(field))
                return;
            xzlua_packed_accessor(state,mt,f.offset,f.size,ElementOf(field.FieldType),writing ? 1 : 0);
        }

        // A record is eligible only if both the generated serializer and
        // IL2CPP agree about every field. Never substitute a vector tag for it.
        readonly Dictionary<Type,IntPtr> records = new Dictionary<Type,IntPtr>();
        [DllImport("xlua")] static extern IntPtr xzlua_record(IntPtr state, int typeHandle, string a, string b, string c);
        [DllImport("xlua")] static extern void xzlua_record_ready(IntPtr state, IntPtr record, int reference);
        [DllImport("xlua")] static extern void xzlua_record_field(IntPtr state, IntPtr layout, IntPtr record, string name);

        internal bool IsRecord(Type type) => type.IsValueType && !type.IsPrimitive && !type.IsGenericType &&
            type.IsLayoutSequential && (!InlineVectors || type != typeof(Vector3)) && HasCustomOp(type);

        internal IntPtr Record(IntPtr state, Type type)
        {
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            if (!allowNativeCalls || !IsRecord(type)) return IntPtr.Zero;
            if (records.TryGetValue(type,out var cached)) return cached;
            records[type] = IntPtr.Zero;
            var fields = type.GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (fields.Length != 3) return IntPtr.Zero;
            var names = new string[3];
            foreach (var field in fields)
            {
                if (!field.IsPublic || field.FieldType != typeof(float) ||
                    !packedFields.TryGetValue((type,field.Name),out var f) || f.size != 12 ||
                    f.offset < 0 || f.offset > 8 || f.offset % 4 != 0 || names[f.offset/4] != null)
                    return IntPtr.Zero;
                names[f.offset/4] = field.Name;
            }
            var handle = GCHandle.Alloc(type);
            try
            {
                return records[type] = xzlua_record(state,GCHandle.ToIntPtr(handle).ToInt32(),names[0],names[1],names[2]);
            }
            finally { handle.Free(); }
#else
            return IntPtr.Zero;
#endif
        }

        internal IntPtr VectorRecord { get; private set; }
        void BindRecord(IntPtr state, Type type, int reference)
        {
            var record = Record(state,type);
            if (record == IntPtr.Zero) return;
            xzlua_record_ready(state,record,reference);
            if (type == typeof(Vector3)) VectorRecord = record;
        }

        internal void BindRecordField(IntPtr state, Type type, int mt, int cls, FieldInfo field)
        {
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            if (!Eligible(type) || field.DeclaringType != type || !SignatureCalls.HasField(field)) return;
            var record = Record(state,field.FieldType);
            if (record != IntPtr.Zero) xzlua_record_field(state,NewLayout(state,type,mt,cls),record,field.Name);
#endif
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
            if (!InlineVectors) return 0;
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
        // pointer in this environment. The host owns the matching Lua strings.
        readonly string[] texts = new string[64];
        [DllImport("xlua")] static extern int xzlua_keep_text(IntPtr state, int handle);
        partial void ObserveField<T>(IntPtr state,T value)
        {
            if (typeof(T)!=typeof(string) || !allowNativeCalls) return;
            string text=value as string;
            if (!CanReuse(text)) return;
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
            IntPtr record = IntPtr.Zero;
            if (!InlineVectors && element == typeof(Vector3))
            {
                record = Record(state,element);
                if (record == IntPtr.Zero) return;
                tag = GetTypeId(state,element);
                xzlua_record_ready(state,record,tag);
                kind = Element.Vector3;
            }
            else if (kind == Element.Vector2 || kind == Element.Vector3)
            {
                if (!HasCustomOp(element)) return;
                tag = VectorTag(state,GetTypeId(state,element),kind == Element.Vector3 ? 3 : 2);
                if (tag == 0) return;
            }
            xzlua_index_plan(plan,kind,list ? 1 : 0,tag,record);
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
#if XZLUA_FRESH_STRINGS
            if (element == Element.Text) writable = false;
#endif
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
            if (InlineVectors && (kind == Element.Vector2 || kind == Element.Vector3))
                xzlua_vector_class(state,cls,kind == Element.Vector3 ? 3 : 2);
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            if (type == typeof(UnityEngine.Transform) ||
                (Eligible(type) && (!type.Assembly.Equals(typeof(string).Assembly) || type==typeof(Dictionary<string,int>))))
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
