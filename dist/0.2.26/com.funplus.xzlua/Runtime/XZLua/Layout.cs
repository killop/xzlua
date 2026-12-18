#if ENABLE_IL2CPP && ((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX || UNITY_STANDALONE_LINUX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && (!UNITY_2023_1_OR_NEWER || XZLUA_FORCE_NATIVE_ABI) && !UNITY_EDITOR && !HOTFIX_ENABLE
#define XZLUA_NATIVE_SUPPORTED
#endif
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
        [DllImport(XZNativeLib.Name)] public static extern ulong xzlua_layout_count(IntPtr state, int kind);
    }

    internal enum NativeSignature
    {
        None, TwoIntegers = 24, SameReceiver = 25, OneInteger = 26, StaticPair = 27, Vector = 28, Text = 33,
        // These signatures retain a real Lua C frame for reentry or allocation.
        Notify = 64, IntOut, GetVector, SetVector, ConstructRecord, CombineRecords, TransformRecord,
        TextInteger = 73, NotifySingle = 76, NotifyDouble, NotifyEmpty
    }

    public abstract partial class SignatureCalls
    {
        static partial void DeferAction(OverloadMethodWrap candidate, Factory factory, ref Invoke invoke)
        {
            invoke = candidate.DeferAction(factory);
        }
    }

    public partial class OverloadMethodWrap
    {
        NativeSignature ActionShape()
        {
            if (!(method is MethodInfo info) || info.ReturnType != typeof(void) ||
                !info.IsPublic || info.IsStatic || info.IsSpecialName || info.IsVirtual ||
                info.IsGenericMethod || targetType != info.DeclaringType || targetType.IsGenericType ||
                targetType.IsValueType || typeof(UnityEngine.Object).IsAssignableFrom(targetType) ||
                typeof(Delegate).IsAssignableFrom(targetType) || FixedTop < 0 ||
                outPosArray.Length != 0 || !translator.PlainReceiver(targetType))
                return NativeSignature.None;
            if (inputTypes.Length > 1) return NativeSignature.None;
            if (inputTypes.Length == 1 && !translator.UsesDefaultCodec(inputTypes[0])) return NativeSignature.None;
            return inputTypes.Length == 0 ? NumericAction(null,null) : NumericAction(inputTypes[0],checkArray[0]);
        }

        internal static NativeSignature NumericAction(Type t, ObjectCheck check)
        {
            if (t == null) return NativeSignature.NotifyEmpty;
            if (!ReferenceEquals(check,ObjectCheckers.Number)) return NativeSignature.None;
            return t == typeof(int) ? NativeSignature.Notify :
                   t == typeof(float) ? NativeSignature.NotifySingle :
                   t == typeof(double) ? NativeSignature.NotifyDouble : NativeSignature.None;
        }

        [DllImport(XZNativeLib.Name)] static extern int xzlua_try_action(IntPtr state, uint handle, NativeSignature kind,
                                                              out IntPtr error);

        // Selection has already succeeded. First use and the learned frame
        // run the same native adapter. Build the closed CLR delegate only
        // when a receiver or argument actually needs the ordinary readers.
        internal SignatureCalls.Invoke DeferAction(SignatureCalls.Factory factory)
        {
            var kind = translator.NativeActions ? ActionShape() : NativeSignature.None;
            if (kind == NativeSignature.None) return null;
            return Deferred(factory,kind);
        }

        SignatureCalls.Invoke Deferred(SignatureCalls.Factory factory, NativeSignature kind)
        {
            return (IntPtr state, in SignatureCalls.Inputs values) =>
            {
                var handle = GCHandle.Alloc(method);
                try
                {
                    if (ObjectTranslator.TryGCHandleToUInt32(handle, out uint raw))
                    {
                        int status = xzlua_try_action(state,raw,kind,out var error);
                        if (status == 0) return 0;
                        if (status > 0) throw new InvalidOperationException(ObjectTranslator.FormatNativeError(Marshal.PtrToStringUTF8(error)));
                    }
                }
                finally { handle.Free(); }
                direct = SignatureCalls.BindFactory(factory,translator,(MethodInfo)method,this);
                return direct != null ? direct(state,in values) : ReflectSelected(state);
            };
        }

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
            else if (!translator.UseInlineVectors &&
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
            for (int i = 0; i < inputTypes.Length; ++i)
                if (!translator.UsesDefaultCodec(inputTypes[i])) return NativeSignature.None;
            if (method is MethodInfo retInfo && !translator.UsesDefaultCodec(retInfo.ReturnType))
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
            if (targetType == typeof(UnityEngine.Transform) && info.IsSpecialName && !info.IsStatic)
            {
                if (inputTypes.Length == 0 && info.ReturnType == typeof(Vector3)) return NativeSignature.GetVector;
                if (inputTypes.Length == 1 && inputTypes[0] == typeof(Vector3) && info.ReturnType == typeof(void))
                    return NativeSignature.SetVector;
            }
            if (info.IsSpecialName) return NativeSignature.None;
            if (Scalar != null) return NativeSignature.StaticPair;
            if (info.IsStatic || targetType.IsValueType || typeof(UnityEngine.Object).IsAssignableFrom(targetType))
                return NativeSignature.None;
            if (translator.UseInlineVectors && inputTypes.Length == 1 && inputTypes[0] == typeof(Vector3) && info.ReturnType == typeof(Vector3))
                return NativeSignature.Vector;
            if (inputTypes.Length == 1 && info.ReturnType == inputTypes[0] && translator.IsRecord(inputTypes[0]))
                return NativeSignature.TransformRecord;
            if (info.ReturnType == typeof(void)) return ActionShape();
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

        // Guarded overloads are populated only by a successful managed
        // selection. Every competing checker must be a pure tag/arity test.
        internal bool TagStable(out bool variable)
        {
            variable = HasDefalutValue || paramsType != null || inputTypes.Length >= 3;
            if (!(method is MethodInfo m) || !m.IsPublic || m.IsStatic || m.IsVirtual ||
                m.IsSpecialName || m.IsGenericMethod || targetType != m.DeclaringType ||
                targetType.IsValueType || targetType.IsGenericType || !targetNeeded ||
                typeof(UnityEngine.Object).IsAssignableFrom(targetType) ||
                typeof(Delegate).IsAssignableFrom(targetType) || outPosArray.Length != 0) return false;
            if (!translator.UsesDefaultCodec(m.ReturnType)) return false;
            for (int i = 0; i < inputTypes.Length; ++i)
            {
                if (!translator.UsesDefaultCodec(inputTypes[i])) return false;
                if (i == 0 && inputTypes[i] == typeof(string)) continue;
                if (inputTypes[i] != typeof(int) || !ReferenceEquals(checkArray[i], ObjectCheckers.Number))
                    return false;
            }
            // The params coercion rule must never depend on the string's contents.
            return paramsType == null || (paramsType == typeof(int) && inputTypes.Length > 1);
        }

        // Same ABI as an ordinary instance method. Defaults come from the
        // selected CLR description, never from the native dispatch code.
        internal void PublishRoute(IntPtr state, int slot)
        {
            if (direct == null || !(method is MethodInfo m) || m.ReturnType != typeof(int)) return;
            int arity = inputTypes.Length;
            bool array = paramsType != null;
            if (array)
            {
#if XZLUA_FRESH_STRINGS
                return;
#else
                if (arity != 3 || inputTypes[0] != typeof(string) || HasDefalutValue) return;
#endif
            }
            else if (arity < 1 || arity > 3 || inputTypes[0] != typeof(int)) return;
            // At most one trailing Int32 default. Anything else stays managed.
            int value = 0;
            if (HasDefalutValue)
            {
                if (!isOptionalArray[arity-1] || !(defaultValueArray[arity-1] is int fallback)) return;
                value = fallback;
            }
            var target = GCHandle.Alloc(method);
            GCHandle element = default;
            try
            {
                if (!ObjectTranslator.TryGCHandleToUInt32(target, out uint rawTarget)) return;
                uint rawElem = 0;
                if (array)
                {
                    element = GCHandle.Alloc(typeof(int));
                    if (!ObjectTranslator.TryGCHandleToUInt32(element, out rawElem)) return;
                }
                xzlua_learn_route(state,slot,rawTarget,arity,
                                  HasDefalutValue ? 1 : 0,value,rawElem);
            }
            finally
            {
                if (element.IsAllocated) element.Free();
                target.Free();
            }
        }

        [DllImport(XZNativeLib.Name)] static extern void xzlua_learn_route(IntPtr state, int slot,
            uint handle, int arity, int optional, int value, uint element);


        internal bool PublishCall(IntPtr state, int id)
        {
            if (Shape == NativeSignature.None) return false;
            var handle = GCHandle.Alloc(method);
            try
            {
                return ObjectTranslator.TryGCHandleToUInt32(handle, out uint raw) &&
                       xzlua_learn(state,id,raw,Shape,FixedTop,record) != 0;
            }
            finally { handle.Free(); }
        }

        [DllImport(XZNativeLib.Name)] static extern int xzlua_learn(IntPtr state, int slot, uint handle, NativeSignature kind, int count, IntPtr record);
    }

    public partial class MethodWrap
    {
        int observeSlot = -1;
        int registeredSlot = -1;
        bool nativeAllowed;
        bool splitByTag;
        bool observeRoutes;
        OverloadMethodWrap published;

        internal void AttachSlot(int slot, bool native)
        {
            registeredSlot = slot;
            nativeAllowed = native;
        }

        internal bool RegisterSlot(IntPtr state, int slot, bool native)
        {
            AttachSlot(slot,native);
            return pending == null && UseScalar(state);
        }

        partial void OnPrepared(IntPtr state)
        {
            if (registeredSlot >= 0 && UseScalar(state))
                ObjectTranslator.EnableScalar(state,registeredSlot);
        }

        partial void OnCodecsRebound()
        {
            observeSlot = -1;
            observeRoutes = false;
            splitByTag = false;
            published = null;
        }

        bool UseScalar(IntPtr state)
        {
            if (CandidateCount == 1 && !Candidate(0).OwnerTranslator.UsesDefaultCodec(typeof(int))) return false;
            if (nativeAllowed && ObserveFirstCall(state,registeredSlot)) return false;
            return Scalar != null;
        }

        bool ObserveFirstCall(IntPtr state, int slot)
        {
            bool stable = true, variable = false;
            for (int i=0; i<CandidateCount; ++i)
            {
                if (!Candidate(i).TagStable(out bool broad)) { stable = false; break; }
                variable |= broad;
            }
            if (stable && variable)
            {
                observeRoutes = true;
                observeSlot = slot;
                return true;
            }
            for (int i=0; i<CandidateCount; ++i) Candidate(i).PrepareShape(state);
            // Both exact winners are learned independently, after their first
            // successful invocation. Nil and non-Int32 numbers still use Select.
            splitByTag = CandidateCount == 2 &&
                ((overloads[0].Shape == NativeSignature.Text && overloads[1].Shape == NativeSignature.OneInteger) ||
                 (overloads[1].Shape == NativeSignature.Text && overloads[0].Shape == NativeSignature.OneInteger));
            for (int i=0; i<CandidateCount; ++i)
            {
                if (!CanPublish(Candidate(i))) continue;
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
            if (CandidateCount == 1 || splitByTag || selected.Shape == NativeSignature.OneInteger) return true;
            for (int i=0; i<CandidateCount; ++i)
            {
                var other = Candidate(i);
                if (other != selected && (other.FixedTop < 0 || other.FixedTop == selected.FixedTop))
                    return false;
            }
            return true;
        }

        int ExecuteSelected(IntPtr state, OverloadMethodWrap selected, in SignatureCalls.Inputs values)
        {
            int count = selected.Call(state, in values);
            if (observeRoutes)
            {
                if (count == 1) selected.PublishRoute(state,observeSlot);
                return count;
            }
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
        internal bool NativeActions => NativeBinding;
#if XZLUA_INLINE_VECTORS && !XZLUA_BOXED_VECTORS
        internal bool UseInlineVectors => AllowFastVm && InlineVectors;
#else
        internal bool UseInlineVectors => false;
#endif
        internal static string FormatNativeError(string msg) => StripNativeExceptionPrefix(msg);

        // Numeric values match ZLuaElementKind. Only concrete closed layouts
        // whose public accessors were already registered may enter a native IC.
        enum Element { None, Int, Long, Bool, Float, Double, Vector2, Vector3, Text }

        [DllImport(XZNativeLib.Name)] static extern IntPtr xzlua_layout(IntPtr state, uint typeHandle, int mt, int cls);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_field(IntPtr plan, string name, string field, Element element, int shared, int writable);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_publish_class(IntPtr state, IntPtr plan, int methods);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_index_plan(IntPtr plan, Element element, int list, int tag, IntPtr record);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_inline_vectors();
        static bool ProbeInlineVectors()
        {
#if XZLUA_INLINE_VECTORS && !XZLUA_BOXED_VECTORS
            try { return xzlua_inline_vectors() != 0; }
            catch (EntryPointNotFoundException) { return false; }
            catch (DllNotFoundException) { return false; }
#else
            return false;
#endif
        }
        internal static readonly bool InlineVectors = ProbeInlineVectors();
        [DllImport(XZNativeLib.Name)] static extern void xzlua_attach(IntPtr state, IntPtr plan, uint handle, int key);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_detach(IntPtr state, int index, int finalizing);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_vector_class(IntPtr state, int cls, int dimensions);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_vector_tag(IntPtr state, int reference, int dimensions);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_write_vector(IntPtr state, int index, int tag, float x, float y, float z);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_read_vector(IntPtr state, int index, int dimensions, out float x, out float y, out float z);

        sealed class PackedField
        {
            internal readonly int Offset;
            internal readonly int Size;
            internal PackedField(int offset, int size) { Offset = offset; Size = size; }
        }

        // Offsets come from the generated CopyByValue serializer. They are
        // unrelated to the CLR layout, including padding or explicit offsets.
        readonly Dictionary<Type,Dictionary<string,PackedField>> packedFields =
            new Dictionary<Type,Dictionary<string,PackedField>>();
        [DllImport(XZNativeLib.Name,EntryPoint="xzlua_wrap_pool_gc")]
        internal static extern void WrapPoolFinalizer(IntPtr state);
        [DllImport(XZNativeLib.Name)]
        static extern IntPtr xzlua_packed_buffer(IntPtr state, int index, int reference, int size);
        [DllImport(XZNativeLib.Name)]
        static extern void xzlua_packed_accessor(IntPtr state, int mt, int offset, int size, Element kind, int write);

        public abstract partial class ValueBindings
        {
            protected IntPtr ReadPacked(IntPtr state, int index, int reference, int size) =>
                Owner.AllowFastVm ? xzlua_packed_buffer(state,index,reference,size) : IntPtr.Zero;
            protected int ReadVector(IntPtr state, int index, int dimensions, out float x, out float y, out float z)
            {
                if (!Owner.UseInlineVectors) { x = y = z = 0f; return 0; }
                return xzlua_read_vector(state,index,dimensions,out x,out y,out z);
            }
            protected void RegisterPacked(Type type, string name, int offset, int size) =>
                Owner.RegisterPacked(type,name,offset,size);
            protected void BindRecord(IntPtr state, Type type, int reference) =>
                Owner.BindRecord(state,type,reference);
            protected bool WriteVector(IntPtr state, int index, int reference, Vector3 value, int dimensions) =>
                Owner.WriteVector(state,index,reference,value,dimensions);
        }

        void RegisterPacked(Type type, string name, int offset, int size)
        {
            if (UseInlineVectors && (type == typeof(Vector3) || type == typeof(Vector2))) return;
            if (!packedFields.TryGetValue(type,out var fields))
                packedFields[type] = fields = new Dictionary<string,PackedField>();
            fields[name] = new PackedField(offset,size);
        }

        bool TryPackedField(Type type, string name, out PackedField field)
        {
            if (packedFields.TryGetValue(type,out var fields) && fields.TryGetValue(name,out field))
                return true;
            field = null;
            return false;
        }

        internal void BindPackedField(IntPtr state, int mt, Type type, FieldInfo field, bool writing)
        {
            if (!AllowFastVm || field.IsStatic || !field.IsPublic || (writing && (field.IsInitOnly || HasCustomCaster(field.FieldType))) ||
                !TryPackedField(type,field.Name,out var f) || !SignatureCalls.HasField(field))
                return;
            xzlua_packed_accessor(state,mt,f.Offset,f.Size,ElementOf(field.FieldType),writing ? 1 : 0);
        }

        // A record is eligible only if both the generated serializer and
        // IL2CPP agree about every field. Never substitute a vector tag for it.
        [DllImport(XZNativeLib.Name)] static extern IntPtr xzlua_record(IntPtr state, uint typeHandle, string a, string b, string c, int floatHfa);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_record_ready(IntPtr state, IntPtr record, int reference);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_record_field(IntPtr state, IntPtr layout, IntPtr record, string name);

        internal bool IsRecord(Type type) => type.IsValueType && !type.IsPrimitive && !type.IsGenericType &&
            type.IsLayoutSequential && (!UseInlineVectors || type != typeof(Vector3)) && HasCustomOp(type);

        internal IntPtr Record(IntPtr state, Type type)
        {
#if XZLUA_NATIVE_SUPPORTED
            if (!allowNativeCalls || !IsRecord(type)) return IntPtr.Zero;
            var row = GetOrAddRegistration(type);
            if (row.RecordChecked) return row.Record;
            row.RecordChecked = true;
            var fields = type.GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            // Strict ABI whitelist: only homogeneous 3-float (XZ_ABI_FLOAT3) or
            // homogeneous 3-int (XZ_ABI_POD12). Mixed {float, int} 12-byte structs
            // have distinct SysV AMD64 eightbyte classes and stay on managed C#.
            if (fields.Length != 3) return IntPtr.Zero;
            var names = new string[3];
            bool allFloat = true;
            bool allInt = true;
            foreach (var field in fields)
            {
                if (!field.IsPublic || (field.FieldType != typeof(float) && field.FieldType != typeof(int)) ||
                    !TryPackedField(type,field.Name,out var f) || f.Size != 12 ||
                    f.Offset < 0 || f.Offset > 8 || f.Offset % 4 != 0 || names[f.Offset/4] != null)
                    return IntPtr.Zero;
                if (field.FieldType != typeof(float)) allFloat = false;
                if (field.FieldType != typeof(int)) allInt = false;
                names[f.Offset/4] = field.Name;
            }
            if (!allFloat && !allInt) return IntPtr.Zero;
            var handle = GCHandle.Alloc(type);
            try
            {
                if (!TryGCHandleToUInt32(handle, out uint raw)) return IntPtr.Zero;
                return row.Record = xzlua_record(state,raw,names[0],names[1],names[2],allFloat ? 1 : 0);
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
#if XZLUA_NATIVE_SUPPORTED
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
#if XZLUA_INLINE_VECTORS && !XZLUA_BOXED_VECTORS
            if (type == typeof(Vector2)) return Element.Vector2;
            if (type == typeof(Vector3)) return Element.Vector3;
#endif
            return Element.None;
        }

        // Vector tags and metatable references are local to the owning LuaEnv.
        int vector2Tag, vector3Tag;
        bool vector2Replaced, vector3Replaced;
        int VectorTag(IntPtr state, int reference, int dimensions)
        {
            ref bool replaced = ref (dimensions == 3 ? ref vector3Replaced : ref vector2Replaced);
            ref int tag = ref (dimensions == 3 ? ref vector3Tag : ref vector2Tag);
            if (!UseInlineVectors || replaced) return 0;
            if (tag == 0) tag = xzlua_vector_tag(state,reference,dimensions);
            return tag;
        }

        partial void OnMetatableReplaced(IntPtr state, Type type, int typeId)
        {
            if (type == typeof(Vector2))
            {
                vector2Replaced = true;
                vector2Tag = 0;
            }
            else if (type == typeof(Vector3))
            {
                vector3Replaced = true;
                vector3Tag = 0;
            }
            if (typeId > 0)
                xzlua_vector_tag(state, typeId, 0);
        }

        bool WriteVector(IntPtr state, int index, int reference, Vector3 value, int dimensions)
        {
#if XZLUA_INLINE_VECTORS && !XZLUA_BOXED_VECTORS
            int tag = VectorTag(state,reference,dimensions);
            return tag != 0 && xzlua_write_vector(state,index,tag,value.x,value.y,value.z) != 0;
#else
            return false;
#endif
        }

        [DllImport(XZNativeLib.Name)] static extern void xzlua_invalidate_codecs(IntPtr state);

        partial void OnCodecChanged()
        {
            if (AllowFastVm && luaEnv != null && luaEnv.rawL != IntPtr.Zero)
                xzlua_invalidate_codecs(luaEnv.rawL);
        }

        internal static void RetireLayout(IntPtr state, int index, bool finalizing)
        {
            xzlua_detach(state,index,finalizing ? 1 : 0);
        }

#if XZLUA_NATIVE_SUPPORTED

        // Keep the exact CLR string strongly reachable for every borrowed
        // pointer in this environment. The host owns the matching Lua strings.
        readonly string[] texts = new string[64];
        [DllImport(XZNativeLib.Name)] static extern int xzlua_keep_text(IntPtr state, uint handle);
        partial void ObserveField<T>(IntPtr state,T value)
        {
            if (typeof(T)!=typeof(string) || !allowNativeCalls) return;
            string text=value as string;
            if (!CanReuse(text)) return;
            var handle=GCHandle.Alloc(text);
            try
            {
                if (!TryGCHandleToUInt32(handle, out uint raw)) return;
                int slot=xzlua_keep_text(state,raw);
                if (slot>=0) texts[slot]=text;
            }
            finally { handle.Free(); }
        }

        IntPtr NewLayout(IntPtr state, Type type, int mt, int cls)
        {
            if (!allowNativeCalls) return IntPtr.Zero;
            var row = GetOrAddRegistration(type);
            if (row.Layout != IntPtr.Zero) return row.Layout;
            var handle = GCHandle.Alloc(type);
            try
            {
                if (!TryGCHandleToUInt32(handle, out uint raw)) return IntPtr.Zero;
                return row.Layout = xzlua_layout(state,raw,mt,cls);
            }
            finally { handle.Free(); }
        }

        static bool Eligible(Type type) => type.IsClass && !typeof(UnityEngine.Object).IsAssignableFrom(type)
            && !typeof(Delegate).IsAssignableFrom(type) && !type.ContainsGenericParameters;

        void IndexLayout(IntPtr state, IntPtr plan, Type element, bool list)
        {
            if (plan == IntPtr.Zero) return;
            Element kind = ElementOf(element);
            int tag = 0;
            IntPtr record = IntPtr.Zero;
            if (!UseInlineVectors && element == typeof(Vector3))
            {
                record = Record(state,element);
                if (record == IntPtr.Zero) return;
                tag = GetTypeId(state,element);
                xzlua_record_ready(state,record,tag);
                kind = Element.Vector3;
            }
            else if (kind == Element.None) return;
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
#if XZLUA_NATIVE_SUPPORTED
            if (!Eligible(type) || field == null || field.DeclaringType != type ||
                field.IsLiteral || field.IsDefined(typeof(ThreadStaticAttribute),false) ||
                (field.IsPublic && !SignatureCalls.HasField(field))) return;
            var element = ElementOf(field.FieldType);
            if (element == Element.None || (element == Element.Text && (!field.IsPublic || field.IsStatic) ||
                (element == Element.Vector2 || element == Element.Vector3) && !HasCustomOp(field.FieldType))) return;
            if (HasCustomCaster(field.FieldType)) writable = false;
#if XZLUA_FRESH_STRINGS
            if (element == Element.Text) writable = false;
#endif
            PublishField(state,type,mt,cls,name,field.Name,element,field.IsStatic,writable && !field.IsInitOnly);
#endif
        }

#if XZLUA_NATIVE_SUPPORTED
        void PublishField(IntPtr state,Type type,int mt,int cls,string name,string member,Element element,bool shared,bool write)
        {
            var plan = NewLayout(state,type,mt,cls);
            if (plan != IntPtr.Zero) xzlua_field(plan,name,member,element,shared ? 1 : 0,write ? 1 : 0);
        }
#endif

        partial void DeclareField(IntPtr state,Type type,int mt,int cls,string name,Type fieldType,bool write)
        {
#if XZLUA_NATIVE_SUPPORTED
            var element = ElementOf(fieldType);
#if XZLUA_FRESH_STRINGS
            if (element == Element.Text) write = false;
#endif
            PublishField(state,type,mt,cls,name,name,element,false,write);
#endif
        }

        internal void LayoutProperty(IntPtr state, Type type, int mt, int cls, string name, MethodInfo getter)
        {
#if XZLUA_NATIVE_SUPPORTED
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
            if (UseInlineVectors && (kind == Element.Vector2 || kind == Element.Vector3))
                xzlua_vector_class(state,cls,kind == Element.Vector3 ? 3 : 2);
#if XZLUA_NATIVE_SUPPORTED
            if (type == typeof(UnityEngine.Transform) ||
                (Eligible(type) && (!type.Assembly.Equals(typeof(string).Assembly) || type==typeof(Dictionary<string,int>))))
                NewLayout(state,type,mt,cls);
            if (indexed && type.IsGenericType && type.GetGenericTypeDefinition() == typeof(List<>))
                IndexLayout(state,NewLayout(state,type,mt,cls),type.GetGenericArguments()[0],true);
            if (registrations.TryGetValue(type,out var row) && row.Layout != IntPtr.Zero)
                xzlua_publish_class(state,row.Layout,methods);
#endif
        }

        void PublishLayout(IntPtr state, object value, int key)
        {
#if XZLUA_NATIVE_SUPPORTED
            var type = value.GetType();
            var plan = registrations.TryGetValue(type,out var row) ? row.Layout : IntPtr.Zero;
            if (plan == IntPtr.Zero)
            {
                if (!type.IsArray || type.GetArrayRank()!=1 || type != type.GetElementType().MakeArrayType()) return;
                plan = NewLayout(state,type,0,0);
                IndexLayout(state,plan,type.GetElementType(),false);
            }
            if (plan == IntPtr.Zero) return;
            var handle = GCHandle.Alloc(value);
            try
            {
                if (TryGCHandleToUInt32(handle, out uint raw))
                    xzlua_attach(state,plan,raw,key);
            }
            finally { handle.Free(); }
#endif
        }

#if XZLUA_NATIVE_SUPPORTED
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_init(IntPtr state, uint boxHandle, int cacheRef, uint unityTypeHandle);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_pool_shutdown(IntPtr state);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_find(IntPtr state);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_try_push_cached(IntPtr state);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_remove(IntPtr state, int index, int collectReverse);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_replace(IntPtr state, int index, int clearReverse);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_pool_trim(IntPtr state);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_install_import_type(IntPtr state);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_types_init(IntPtr state, IntPtr objectTypeHandle, IntPtr runtimeTypeClassHandle, string primaryAssembly, int freshStrings);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_types_exclude(IntPtr state, IntPtr runtimeTypeHandle);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_find_native_type(IntPtr state, IntPtr runtimeTypeHandle, int allowCreate, out IntPtr layout);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_push_native_cls(IntPtr state, int typeId);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_adopt_native_type(IntPtr state, int typeId);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_type_by_id(IntPtr state, int typeId);

        static readonly LuaDLL.lua_CSFunction materializeCallback = MaterializeNativeType;
        object[] bridgeBox;
        GCHandle bridgeBoxHandle;
        internal bool NativePoolActive { get; private set; }
        bool nativeTypesActive;
#if XZLUA_TRACE
        long lastNativeTyped;
#endif

        internal void InitNativeStorage(IntPtr state)
        {
            if (!allowNativeCalls) return;
            bridgeBox = new object[1];
            bridgeBoxHandle = GCHandle.Alloc(bridgeBox);
            var unityHandle = GCHandle.Alloc(typeof(UnityEngine.Object));
            bool ok = false;
            try
            {
                if (TryGCHandleToUInt32(bridgeBoxHandle, out uint rawBox) &&
                    TryGCHandleToUInt32(unityHandle, out uint rawUnity))
                {
                    ok = xzlua_pool_init(state, rawBox, cacheRef, rawUnity) != 0;
                }
            }
            catch (EntryPointNotFoundException) { ok = false; }
            catch (DllNotFoundException) { ok = false; }
            finally { unityHandle.Free(); }
            if (ok)
            {
                NativePoolActive = true;
                objects.AttachRetireHook(state, cacheRef);
                objects.AttachNative(state, bridgeBox);
            }
            else
            {
                bridgeBoxHandle.Free();
                bridgeBox = null;
                // Managed ObjectPool fallback MUST still retire borrowed XZObject::receiver
                // pointers whenever PublishLayout/xzlua_attach is active; fail closed if
                // xzlua_retire_slot is missing from a mismatched legacy plugin.
                if (ObjectPool.ProbeRetireSlot(state, cacheRef))
                    objects.AttachRetireHook(state, cacheRef);
                else
                    DisableNativeCalls();
            }
        }

        internal void InstallNativeImport(IntPtr state)
        {
            if (!NativePoolActive) return;
            try { xzlua_install_import_type(state); }
            catch (EntryPointNotFoundException) {}
        }

        internal void ActivateNativeTypes(IntPtr state)
        {
            if (!NativePoolActive) return;
            foreach (var t in delayWrap.Keys) ExcludeNativeType(state, t);
            foreach (var t in aliasCfg.Keys) ExcludeNativeType(state, t);
            foreach (var t in privateAccessibleFlags.Keys) ExcludeNativeType(state, t);
            Utils.GetExtensionMethodsOf(typeof(object));
            if (InternalGlobals.extensionMethodMap != null)
                foreach (var t in InternalGlobals.extensionMethodMap.Keys) ExcludeNativeType(state, t);
            foreach (var t in custom_push_funcs.Keys) ExcludeNativeType(state, t);
            foreach (var t in custom_get_funcs.Keys) ExcludeNativeType(state, t);

            int top = LuaDLL.Lua.lua_gettop(state);
            Push(state, typeof(object));
            LuaDLL.Lua.lua_pushstdcallcfunction(state, metaFunctions.GcMeta);
            LuaDLL.Lua.lua_pushstdcallcfunction(state, metaFunctions.ToStringMeta);
            LuaDLL.Lua.lua_pushstdcallcfunction(state, materializeCallback);
            string primaryAsm = typeof(ObjectTranslator).Assembly.GetName().Name + ".dll";
#if XZLUA_FRESH_STRINGS
            const int freshStrings = 1;
#else
            const int freshStrings = 0;
#endif
            try
            {
                nativeTypesActive = xzlua_types_init(state, typeof(object).TypeHandle.Value,
                    typeof(object).GetType().TypeHandle.Value, primaryAsm, freshStrings) != 0;
            }
            catch (EntryPointNotFoundException) { nativeTypesActive = false; }
            catch (DllNotFoundException) { nativeTypesActive = false; }
            if (!nativeTypesActive) LuaDLL.Lua.lua_settop(state, top);
        }

        internal void ExcludeNativeType(IntPtr state, Type type)
        {
            if (!NativePoolActive || type == null || state == IntPtr.Zero) return;
            try { xzlua_types_exclude(state, type.TypeHandle.Value); }
            catch (EntryPointNotFoundException) {}
        }

        internal bool TryPushCachedNative(IntPtr state, object obj)
        {
            if (!NativePoolActive) return false;
            bridgeBox[0] = obj;
            try { return xzlua_pool_try_push_cached(state) != 0; }
            finally { bridgeBox[0] = null; }
        }

        internal int TryFindNativeIndex(IntPtr state, object obj)
        {
            if (!NativePoolActive) return -1;
            bridgeBox[0] = obj;
            try { return xzlua_pool_find(state); }
            finally { bridgeBox[0] = null; }
        }

        internal int AddNativeObject(object obj, bool isValueType, bool isEnum)
        {
            return objects.AddNativeWithReverse(obj, !isValueType && !isEnum, isEnum);
        }

        internal bool CollectNativeObject(int index)
        {
            if (!NativePoolActive) return false;
            int found = xzlua_pool_remove(luaEnv.rawL, index, 1);
            object o = bridgeBox[0];
            bridgeBox[0] = null;
            objects.ClearNativePublisher(index);
            if (found != 0 && o != null)
                ClearCachedObjectMapping(o, index);
            return true;
        }

        internal bool ReleaseNativeObject(int index)
        {
            if (!NativePoolActive) return false;
            bridgeBox[0] = null;
            int replaced = xzlua_pool_replace(luaEnv.rawL, index, 1);
            object o = bridgeBox[0];
            bridgeBox[0] = null;
            objects.ClearNativePublisher(index);
            if (replaced != 0 && o != null)
                ClearCachedObjectMapping(o, index);
            return true;
        }

        internal bool TryAdoptNativeType(IntPtr state, Type type, out int typeId)
        {
            typeId = 0;
            if (!nativeTypesActive || type == null) return false;
            int allowCreate = (!delayWrap.ContainsKey(type) && !aliasCfg.ContainsKey(type) &&
                !privateAccessibleFlags.ContainsKey(type) && !HasAnyCustomCaster &&
                !custom_push_funcs.ContainsKey(type) && !custom_get_funcs.ContainsKey(type) &&
                (InternalGlobals.extensionMethodMap == null || !InternalGlobals.extensionMethodMap.ContainsKey(type))) ? 1 : 0;
            typeId = xzlua_find_native_type(state, type.TypeHandle.Value, allowCreate, out var plan);
            if (typeId <= 0) return false;
            var row = GetOrAddRegistration(type);
            if (row.Adopting) return true;
            AdoptNativeRegistration(state, type, typeId, plan);
            if (!TryTypeId(type, out typeId))
                throw new OutOfMemoryException("Failed to adopt native Lua type " + type);
            return true;
        }

        internal Type TryNativeTypeById(IntPtr state, int typeId)
        {
            if (!nativeTypesActive) return null;
            if (xzlua_type_by_id(state, typeId) == 0) return null;
            var type = bridgeBox[0] as Type;
            bridgeBox[0] = null;
            return type;
        }

        void AdoptNativeRegistration(IntPtr state, Type type, int typeId, IntPtr plan)
        {
            var row = GetOrAddRegistration(type);
            if (row.Id != 0 || row.Adopting) return;
            row.Adopting = true;
            int top = LuaDLL.Lua.lua_gettop(state);
            try
            {
                LuaDLL.Lua.lua_checkstack(state, 12);
                // Push [type, cls, cls_index, cls_newindex] so xzlua_adopt_native_type
                // atomically populates LuaIndexs, LuaNewIndexs, LuaClassIndexs, LuaClassNewIndexs,
                // CS[type], cls.UnderlyingSystemType, and clsMeta.__index/__newindex.
                // Commit row.Id / row.Loaded / typeMap ONLY after native adoption succeeds.
                Push(state, type);
                if (xzlua_push_native_cls(state, typeId) == 0) Utils.LoadCSTable(state, type);
                LuaDLL.Lua.lua_newtable(state); // cls_getter (upvalue 1 of cls_indexer)
                LuaDLL.Lua.lua_pushvalue(state, -2); // cls_field (upvalue 2 of cls_indexer, never nil!)
                Push(state, type.BaseType);
                LuaDLL.Lua.xlua_pushasciistring(state, Utils.LuaClassIndexsFieldName);
                LuaDLL.Lua.lua_rawget(state, LuaIndexes.LUA_REGISTRYINDEX);
                LuaDLL.Lua.gen_cls_indexer(state);
                LuaDLL.Lua.lua_newtable(state); // cls_setter (upvalue 1 of cls_newindexer)
                Push(state, type.BaseType);
                LuaDLL.Lua.xlua_pushasciistring(state, Utils.LuaClassNewIndexsFieldName);
                LuaDLL.Lua.lua_rawget(state, LuaIndexes.LUA_REGISTRYINDEX);
                LuaDLL.Lua.gen_cls_newindexer(state);
                if (xzlua_adopt_native_type(state, typeId) != 0)
                {
                    row.Id = typeId;
                    row.Status = LoadStatus.Ready;
                    row.Layout = plan;
                    typeMap[typeId] = type;
                }
            }
            finally
            {
                LuaDLL.Lua.lua_settop(state, top);
                row.Adopting = false;
            }
        }

        [MonoPInvokeCallback(typeof(LuaDLL.lua_CSFunction))]
        static int MaterializeNativeType(IntPtr state)
        {
            try
            {
                var translator = ObjectTranslatorPool.Instance.Find(state);
                return translator.HandleMaterialize(state);
            }
            catch (Exception e)
            {
                return LuaDLL.Lua.luaL_error(state, "c# exception in materialize:" + e);
            }
        }

        int HandleMaterialize(IntPtr state)
        {
            int typeId = LuaDLL.Lua.xlua_tointeger(state, 1);
            int op = LuaDLL.Lua.xlua_tointeger(state, 2);
            string member = LuaDLL.Lua.lua_isstring(state, 3) ? LuaDLL.Lua.lua_tostring(state, 3) : null;
            // Fetch System.Type synchronously AFTER Lua stack args are read so a Lua GC
            // finalizer triggered during callMaterialize can never clobber bridgeBox[0].
            var type = TryNativeTypeById(state, typeId);
            if (type == null) return LuaDLL.Lua.luaL_error(state, "missing native CLR type");
            xzlua_find_native_type(state, type.TypeHandle.Value, 0, out var plan);
            AdoptNativeRegistration(state, type, typeId, plan);
            switch (op)
            {
                case 0: // UnderlyingSystemType
                    Push(state, type);
                    return 1;
                case 1: // ClsIndex — installed atomically by AdoptNativeRegistration
                    if (!TryTypeId(type, out _))
                        return LuaDLL.Lua.luaL_error(state, "native type adoption incomplete: " + type);
                    LuaDLL.Lua.xlua_pushasciistring(state, Utils.LuaClassIndexsFieldName);
                    LuaDLL.Lua.lua_rawget(state, LuaIndexes.LUA_REGISTRYINDEX);
                    Push(state, type);
                    LuaDLL.Lua.lua_rawget(state, -2);
                    LuaDLL.Lua.lua_remove(state, -2);
                    return 1;
                case 2: // ClsNewIndex — installed atomically by AdoptNativeRegistration
                    if (!TryTypeId(type, out _))
                        return LuaDLL.Lua.luaL_error(state, "native type adoption incomplete: " + type);
                    LuaDLL.Lua.xlua_pushasciistring(state, Utils.LuaClassNewIndexsFieldName);
                    LuaDLL.Lua.lua_rawget(state, LuaIndexes.LUA_REGISTRYINDEX);
                    Push(state, type);
                    LuaDLL.Lua.lua_rawget(state, -2);
                    LuaDLL.Lua.lua_remove(state, -2);
                    return 1;
                case 3: // Constructor
                    PushConstructor(state, type, false);
                    return 1;
                case 4: // Event
                    PushDeclaredEvent(state, type, member);
                    return 1;
                case 5: // FieldGet
                case 6: // FieldSet
                {
                    var field = type.GetField(member, BindingFlags.Instance | BindingFlags.Public | BindingFlags.DeclaredOnly);
                    if (field == null) return LuaDLL.Lua.luaL_error(state, "missing field " + member);
                    bool writing = op == 6;
                    var fn = SignatureCalls.Accessor(this, field, writing)
                        ?? SignatureCalls.BindPrimitiveField(this, field, writing)
                        ?? (writing ? Utils.genFieldSetter(type, field, this) : Utils.genFieldGetter(type, field, this));
                    PushFixCSFunction(state, fn);
                    return 1;
                }
                case 7: // Method
                {
                    var m = type.GetMethod(member, BindingFlags.DeclaredOnly | BindingFlags.Public | BindingFlags.Instance);
                    if (m == null) return LuaDLL.Lua.luaL_error(state, "missing method " + member);
                    var fn = new LuaDLL.lua_CSFunction(methodWrapsCache._GenMethodWrap(type, member, new MethodBase[] { m }).Call);
                    PushFixCSFunction(state, fn);
                    return 1;
                }
                default:
                    return 0;
            }
        }

        partial void TrimNativeIdentities(ref bool handled)
        {
            if (!NativePoolActive) return;
            xzlua_pool_trim(luaEnv.rawL);
            handled = true;
        }

        partial void ShutdownNativeStorage()
        {
            objects.DetachNative();
            NativePoolActive = false;
            nativeTypesActive = false;
            if (bridgeBoxHandle.IsAllocated) bridgeBoxHandle.Free();
            bridgeBox = null;
        }

        partial void SyncNativeTrace(IntPtr state)
        {
#if XZLUA_TRACE
            if (!nativeTypesActive) return;
            long current = (long)XZDiagnostics.xzlua_layout_count(state, 13);
            long delta = current - lastNativeTyped;
            if (delta > 0)
            {
                lastNativeTyped = current;
                XZDiagnostics.Typed += delta;
            }
#endif
        }
#else
        internal bool NativePoolActive => false;
        internal void InitNativeStorage(IntPtr state) {}
        internal void InstallNativeImport(IntPtr state) {}
        internal void ActivateNativeTypes(IntPtr state) {}
        internal void ExcludeNativeType(IntPtr state, Type type) {}
        internal bool TryPushCachedNative(IntPtr state, object obj) => false;
        internal int TryFindNativeIndex(IntPtr state, object obj) => -1;
        internal int AddNativeObject(object obj, bool isValueType, bool isEnum) => -1;
        internal bool CollectNativeObject(int index) => false;
        internal bool ReleaseNativeObject(int index) => false;
        internal bool TryAdoptNativeType(IntPtr state, Type type, out int typeId) { typeId = 0; return false; }
        internal Type TryNativeTypeById(IntPtr state, int typeId) => null;
#endif
    }

    public partial class ObjectPool
    {
#if XZLUA_NATIVE_SUPPORTED
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_add(IntPtr state, int trackReverse, int managedCleanup);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_get(IntPtr state, int index);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_replace(IntPtr state, int index, int clearReverse);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_remove(IntPtr state, int index, int collectReverse);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_pool_mark_cleanup(IntPtr state, int index);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_pool_clear(IntPtr state);
        [DllImport(XZNativeLib.Name)] static extern void xzlua_retire_slot(IntPtr state, int cacheRef, int slot);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_pool_check_next(IntPtr state, int checkPos, int maxCheck, out int nextPos, out int scanned);

        IntPtr nativeState;
        IntPtr retireState;
        int retireCacheRef;
        object[] nativeBox;
        Dictionary<int, WeakReference> nativePublishers;

        internal static bool ProbeRetireSlot(IntPtr state, int cacheRef)
        {
            try
            {
                xzlua_retire_slot(state, cacheRef, -1);
                return true;
            }
            catch (EntryPointNotFoundException) { return false; }
            catch (DllNotFoundException) { return false; }
        }

        internal void AttachRetireHook(IntPtr state, int cacheRef)
        {
            retireState = state;
            retireCacheRef = cacheRef;
        }

        internal void AttachNative(IntPtr state, object[] box)
        {
            nativeState = state;
            nativeBox = box;
        }

        internal void DetachNative()
        {
            nativeState = IntPtr.Zero;
            retireState = IntPtr.Zero;
            retireCacheRef = 0;
            nativeBox = null;
            nativePublishers = null;
        }

        partial void RetireNativeSlot(int index)
        {
            if (retireState != IntPtr.Zero && retireCacheRef > 0)
                xzlua_retire_slot(retireState, retireCacheRef, index);
        }

        internal void ClearNativePublisher(int index)
        {
            nativePublishers?.Remove(index);
        }

        internal int AddNativeWithReverse(object obj, bool trackReverse, bool managedCleanup)
        {
            nativeBox[0] = obj;
            int idx;
            try { idx = xzlua_pool_add(nativeState, trackReverse ? 1 : 0, managedCleanup ? 1 : 0); }
            finally { nativeBox[0] = null; }
            if (idx < 0) throw new OutOfMemoryException("XZLua native object pool allocation failed.");
            return idx;
        }

        internal bool TryNativePublisher(int index, out WeakReference publisher)
        {
            if (nativeState == IntPtr.Zero) { publisher = null; return false; }
            if (nativePublishers == null) nativePublishers = new Dictionary<int, WeakReference>();
            if (!nativePublishers.TryGetValue(index, out publisher))
            {
                publisher = new WeakReference(Get(index));
                nativePublishers[index] = publisher;
                xzlua_pool_mark_cleanup(nativeState, index);
            }
            return true;
        }

        internal bool TryNativeCheck(int checkPos, int maxCheck, Func<object, bool> checker, out int nextPos)
        {
            if (nativeState == IntPtr.Zero) { nextPos = 0; return false; }
            int remaining = maxCheck;
            int pos = checkPos;
            while (remaining > 0)
            {
                int slot = xzlua_pool_check_next(nativeState, pos, remaining, out int next, out int scanned);
                if (slot < 0) { nextPos = next; return true; }
                object current = nativeBox[0];
                nativeBox[0] = null;
                if (current != null && !checker(current))
                {
                    nativeBox[0] = null;
                    xzlua_pool_replace(nativeState, slot, 1);
                    nativeBox[0] = null;
                    nativePublishers?.Remove(slot);
                }
                remaining -= scanned > 0 ? scanned : 1;
                pos = next;
            }
            nextPos = pos;
            return true;
        }

        partial void NativeClear(ref bool handled)
        {
            if (nativeState == IntPtr.Zero) return;
            handled = true;
            xzlua_pool_clear(nativeState);
            nativePublishers = null;
        }

        partial void NativeAdd(object obj, ref int result, ref bool handled)
        {
            if (nativeState == IntPtr.Zero) return;
            handled = true;
            nativeBox[0] = obj;
            try { result = xzlua_pool_add(nativeState, 0, 0); }
            finally { nativeBox[0] = null; }
            if (result < 0) throw new OutOfMemoryException("XZLua native object pool allocation failed.");
        }

        partial void NativeGet(int index, ref object result, ref bool handled)
        {
            if (nativeState == IntPtr.Zero) return;
            handled = true;
            if (xzlua_pool_get(nativeState, index) != 0)
            {
                result = nativeBox[0];
                nativeBox[0] = null;
            }
        }

        partial void NativeTryGet(int index, ref object obj, ref bool found, ref bool handled)
        {
            if (nativeState == IntPtr.Zero) return;
            handled = true;
            if (xzlua_pool_get(nativeState, index) != 0)
            {
                obj = nativeBox[0];
                nativeBox[0] = null;
                found = true;
            }
        }

        partial void NativeReplace(int index, object obj, ref object old, ref bool handled)
        {
            if (nativeState == IntPtr.Zero) return;
            handled = true;
            nativeBox[0] = obj;
            try
            {
                if (xzlua_pool_replace(nativeState, index, 1) != 0)
                    old = nativeBox[0];
            }
            finally { nativeBox[0] = null; }
            nativePublishers?.Remove(index);
        }

        partial void NativeRemove(int index, ref object old, ref bool handled)
        {
            if (nativeState == IntPtr.Zero) return;
            handled = true;
            if (xzlua_pool_remove(nativeState, index, 0) != 0)
            {
                old = nativeBox[0];
                nativeBox[0] = null;
            }
            nativePublishers?.Remove(index);
        }
#else
        internal bool TryNativePublisher(int index, out WeakReference publisher) { publisher = null; return false; }
        internal bool TryNativeCheck(int checkPos, int maxCheck, Func<object, bool> checker, out int nextPos) { nextPos = 0; return false; }
#endif
    }
}
