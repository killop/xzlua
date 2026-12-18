#if ENABLE_IL2CPP && ((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX || UNITY_STANDALONE_LINUX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && (!UNITY_2023_1_OR_NEWER || XZLUA_FORCE_NATIVE_ABI) && !UNITY_EDITOR && !HOTFIX_ENABLE
#define XZLUA_NATIVE_SUPPORTED
#endif
using System;
using System.Runtime.InteropServices;
using Vector3 = UnityEngine.Vector3;

namespace XLua
{
    // Numeric values match ZLuaElementKind. Only concrete closed layouts
    // whose public accessors were already registered may enter a native IC.
    internal enum XZElement { None, Int, Long, Bool, Float, Double, Vector2, Vector3, Text }

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    internal delegate int XZScalarCallback(IntPtr state, int slot, int left, int right, out int result);

    /// <summary>
    /// Host hook for dynamic Editor DLL reload (e.g. ENABLE_DLL_RELOAD) when built with XZLUA_DYNAMIC_NATIVE.
    /// Under default builds every XZNativeApi call binds directly via [DllImport(XZNativeLib.Name)] with zero overhead.
    /// </summary>
    public static class XZNativeLoader
    {
        public static bool IsDynamicMode =>
#if XZLUA_DYNAMIC_NATIVE
            true;
#else
            false;
#endif

        public static bool IsDynamicBound =>
#if XZLUA_DYNAMIC_NATIVE
            XZNativeApi.IsBound;
#else
            true;
#endif

        public static void BindDynamic(Func<string, IntPtr> resolveSymbol)
        {
#if XZLUA_DYNAMIC_NATIVE
            XZNativeApi.BindDynamic(resolveSymbol);
#endif
        }

        public static void UnbindDynamic()
        {
#if XZLUA_DYNAMIC_NATIVE
            XZNativeApi.UnbindDynamic();
#endif
        }
    }

    // Single centralized P/Invoke surface for ALL xzlua_* and zlua_fast_* symbols
    // exported by the xlua native plugin (Win64 / macOS / Linux / Android / iOS / PS5).
    internal static class XZNativeApi
    {
#if !XZLUA_DYNAMIC_NATIVE
        // --- Diagnostics & JIT counters ---
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern ulong xzlua_jit_entries();
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern ulong xzlua_compiled_calls();
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern ulong xzlua_cached_calls();
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_jit_enabled();
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern ulong xzlua_layout_count(IntPtr state, int kind);

        // --- Scalar host & callback slots ---
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_bind(IntPtr state, int slot, XZScalarCallback callback);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_set_error(string message);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_enable_scalar(IntPtr state, int slot, XZScalarCallback callback);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_defer_names(IntPtr state, int methods, int count);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_catalog_action(IntPtr state, int slot, IntPtr method, NativeSignature kind, out IntPtr error);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_set_il2cpp_pcall(IntPtr fn);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_probe_abi(uint sentinelObjHandle, uint sentinelTypeHandle,
            uint sentinelArrayHandle, uint addMethodHandle, uint vecMethodHandle,
            uint pod12MethodHandle, uint throwMethodHandle, out uint mask);

        // --- Actions, routes & method learning ---
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_try_action(IntPtr state, uint handle, NativeSignature kind, out IntPtr error);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_learn_route(IntPtr state, int slot, uint handle, int arity, int optional, int value, uint element);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_learn(IntPtr state, int slot, uint handle, NativeSignature kind, int count, IntPtr record);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_bind_event(IntPtr state, int slot, int offset, uint method);

        // --- Layout, vectors, packed structs & codec invalidation ---
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern IntPtr xzlua_layout(IntPtr state, uint typeHandle, int mt, int cls);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_field(IntPtr plan, string name, string field, XZElement element, int shared, int writable);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_publish_class(IntPtr state, IntPtr plan, int methods);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_index_plan(IntPtr plan, XZElement element, int list, int tag, IntPtr record);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_inline_vectors();
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_attach(IntPtr state, IntPtr plan, uint handle, int key);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_detach(IntPtr state, int index, int finalizing);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_vector_class(IntPtr state, int cls, int dimensions);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_vector_tag(IntPtr state, int reference, int dimensions);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_write_vector(IntPtr state, int index, int tag, float x, float y, float z);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_read_vector(IntPtr state, int index, int dimensions, out float x, out float y, out float z);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_wrap_pool_gc(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern IntPtr xzlua_packed_buffer(IntPtr state, int index, int reference, int size);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_packed_accessor(IntPtr state, int mt, int offset, int size, XZElement kind, int write);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern IntPtr xzlua_record(IntPtr state, uint typeHandle, string a, string b, string c, int floatHfa);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_record_ready(IntPtr state, IntPtr record, int reference);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_record_field(IntPtr state, IntPtr layout, IntPtr record, string name);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_invalidate_codecs(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_keep_text(IntPtr state, uint handle);

        // --- Native object pool & native type registry ---
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_init(IntPtr state, uint boxHandle, int cacheRef, uint unityTypeHandle);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_pool_shutdown(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_add(IntPtr state, int trackReverse, int managedCleanup);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_get(IntPtr state, int index);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_find(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_try_push_cached(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_remove(IntPtr state, int index, int collectReverse);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_replace(IntPtr state, int index, int clearReverse);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_pool_mark_cleanup(IntPtr state, int index);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_pool_clear(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_pool_trim(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_retire_slot(IntPtr state, int cacheRef, int slot);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_pool_check_next(IntPtr state, int checkPos, int maxCheck, out int nextPos, out int scanned);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_install_import_type(IntPtr state);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_types_init(IntPtr state, IntPtr objectTypeHandle, IntPtr runtimeTypeClassHandle, string primaryAssembly, int freshStrings);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern void xzlua_types_exclude(IntPtr state, IntPtr runtimeTypeHandle);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_find_native_type(IntPtr state, IntPtr runtimeTypeHandle, int allowCreate, out IntPtr layout);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_push_native_cls(IntPtr state, int typeId);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_adopt_native_type(IntPtr state, int typeId);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_type_by_id(IntPtr state, int typeId);

        // --- Fast VM table & call helpers ---
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern IntPtr zlua_fast_intern_shortstr(IntPtr state, byte[] key, UIntPtr length, int root, int index);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int zlua_fast_tbl_get_i32_ts(IntPtr state, int id, IntPtr key, out int value);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int zlua_fast_tbl_set_i32_ts(IntPtr state, int id, IntPtr key, int value);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int zlua_fast_tbl_get_i64_ts(IntPtr state, int id, IntPtr key, out long value);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int zlua_fast_tbl_set_i64_ts(IntPtr state, int id, IntPtr key, long value);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int zlua_fast_tbl_get_f64_ts(IntPtr state, int id, IntPtr key, out double value);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int zlua_fast_tbl_set_f64_ts(IntPtr state, int id, IntPtr key, double value);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_call_pair(IntPtr state, int err, int func, int a, int b, out int result);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_call_vector(IntPtr state, int err, int func, int tag, ref Vector3 input, out Vector3 result);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_call_record(IntPtr state, int err, int func, IntPtr record, ref Vector3 input, out Vector3 result);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_call_text(IntPtr state, int err, int fn, IntPtr key, out int result);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_call_pair_member(IntPtr state, int err, int fn, IntPtr key, int a, int b, out int result);
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        internal static extern int xzlua_notify(IntPtr state, int err, int fn, int arg);
#else
        // Dynamic symbol table for Editor DLL hot-reload hosts (define XZLUA_DYNAMIC_NATIVE
        // and call XZNativeLoader.BindDynamic(resolveSymbol) right after loading xlua_*.dll).
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate ulong D_u64_void();
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_i32_void();
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate ulong D_layout_count(IntPtr state, int kind);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_bind(IntPtr state, int slot, XZScalarCallback callback);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_set_error(string message);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_enable_scalar(IntPtr state, int slot, XZScalarCallback callback);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_defer_names(IntPtr state, int methods, int count);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_catalog_action(IntPtr state, int slot, IntPtr method, NativeSignature kind, out IntPtr error);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_void_ptr(IntPtr p);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_probe_abi(uint a, uint b, uint c, uint d, uint e, uint f, uint g, out uint mask);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_try_action(IntPtr state, uint handle, NativeSignature kind, out IntPtr error);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_learn_route(IntPtr state, int slot, uint handle, int arity, int optional, int value, uint element);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_learn(IntPtr state, int slot, uint handle, NativeSignature kind, int count, IntPtr record);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_bind_event(IntPtr state, int slot, int offset, uint method);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate IntPtr D_layout(IntPtr state, uint typeHandle, int mt, int cls);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_field(IntPtr plan, string name, string field, XZElement element, int shared, int writable);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_publish_class(IntPtr state, IntPtr plan, int methods);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_index_plan(IntPtr plan, XZElement element, int list, int tag, IntPtr record);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_attach(IntPtr state, IntPtr plan, uint handle, int key);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_void_pi_i(IntPtr state, int a, int b);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_i32_pi_i(IntPtr state, int a, int b);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_write_vector(IntPtr state, int index, int tag, float x, float y, float z);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_read_vector(IntPtr state, int index, int dimensions, out float x, out float y, out float z);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate IntPtr D_packed_buffer(IntPtr state, int index, int reference, int size);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_packed_accessor(IntPtr state, int mt, int offset, int size, XZElement kind, int write);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate IntPtr D_record(IntPtr state, uint typeHandle, string a, string b, string c, int floatHfa);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_record_ready(IntPtr state, IntPtr record, int reference);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_record_field(IntPtr state, IntPtr layout, IntPtr record, string name);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_keep_text(IntPtr state, uint handle);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_pool_init(IntPtr state, uint boxHandle, int cacheRef, uint unityTypeHandle);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_i32_p(IntPtr state);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_i32_pi(IntPtr state, int a);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_void_pi(IntPtr state, int a);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_pool_check_next(IntPtr state, int checkPos, int maxCheck, out int nextPos, out int scanned);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_types_init(IntPtr state, IntPtr objectTypeHandle, IntPtr runtimeTypeClassHandle, string primaryAssembly, int freshStrings);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void D_types_exclude(IntPtr state, IntPtr runtimeTypeHandle);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_find_native_type(IntPtr state, IntPtr runtimeTypeHandle, int allowCreate, out IntPtr layout);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate IntPtr D_intern_shortstr(IntPtr state, byte[] key, UIntPtr length, int root, int index);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_tbl_get_i32(IntPtr state, int id, IntPtr key, out int value);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_tbl_set_i32(IntPtr state, int id, IntPtr key, int value);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_tbl_get_i64(IntPtr state, int id, IntPtr key, out long value);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_tbl_set_i64(IntPtr state, int id, IntPtr key, long value);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_tbl_get_f64(IntPtr state, int id, IntPtr key, out double value);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_tbl_set_f64(IntPtr state, int id, IntPtr key, double value);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_call_pair(IntPtr state, int err, int func, int a, int b, out int result);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_call_vector(IntPtr state, int err, int func, int tag, ref Vector3 input, out Vector3 result);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_call_record(IntPtr state, int err, int func, IntPtr record, ref Vector3 input, out Vector3 result);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_call_text(IntPtr state, int err, int fn, IntPtr key, out int result);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_call_pair_member(IntPtr state, int err, int fn, IntPtr key, int a, int b, out int result);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int D_notify(IntPtr state, int err, int fn, int arg);

        static D_u64_void _jit_entries, _compiled_calls, _cached_calls;
        static D_i32_void _jit_enabled, _inline_vectors;
        static D_layout_count _layout_count;
        static D_bind _bind;
        static D_set_error _set_error;
        static D_enable_scalar _enable_scalar;
        static D_defer_names _defer_names;
        static D_catalog_action _catalog_action;
        static D_void_ptr _set_il2cpp_pcall, _wrap_pool_gc, _invalidate_codecs, _pool_shutdown, _pool_clear, _pool_trim;
        static D_probe_abi _probe_abi;
        static D_try_action _try_action;
        static D_learn_route _learn_route;
        static D_learn _learn;
        static D_bind_event _bind_event;
        static D_layout _layout;
        static D_field _field;
        static D_publish_class _publish_class;
        static D_index_plan _index_plan;
        static D_attach _attach;
        static D_void_pi_i _detach, _vector_class, _retire_slot;
        static D_i32_pi_i _vector_tag, _pool_add, _pool_remove, _pool_replace;
        static D_write_vector _write_vector;
        static D_read_vector _read_vector;
        static D_packed_buffer _packed_buffer;
        static D_packed_accessor _packed_accessor;
        static D_record _record;
        static D_record_ready _record_ready;
        static D_record_field _record_field;
        static D_keep_text _keep_text;
        static D_pool_init _pool_init;
        static D_i32_p _pool_find, _pool_try_push_cached, _install_import_type;
        static D_i32_pi _pool_get, _push_native_cls, _adopt_native_type, _type_by_id;
        static D_void_pi _pool_mark_cleanup;
        static D_pool_check_next _pool_check_next;
        static D_types_init _types_init;
        static D_types_exclude _types_exclude;
        static D_find_native_type _find_native_type;
        static D_intern_shortstr _intern_shortstr;
        static D_tbl_get_i32 _tbl_get_i32;
        static D_tbl_set_i32 _tbl_set_i32;
        static D_tbl_get_i64 _tbl_get_i64;
        static D_tbl_set_i64 _tbl_set_i64;
        static D_tbl_get_f64 _tbl_get_f64;
        static D_tbl_set_f64 _tbl_set_f64;
        static D_call_pair _call_pair;
        static D_call_vector _call_vector;
        static D_call_record _call_record;
        static D_call_text _call_text;
        static D_call_pair_member _call_pair_member;
        static D_notify _notify;

        internal static bool IsBound { get; private set; }

        static T Resolve<T>(Func<string, IntPtr> resolver, string name) where T : class
        {
            IntPtr p = resolver(name);
            return p == IntPtr.Zero ? null : Marshal.GetDelegateForFunctionPointer<T>(p);
        }

        static T Require<T>(T fn, string name) where T : class
        {
            if (fn == null) throw new EntryPointNotFoundException("XZLua dynamic native symbol not bound: " + name);
            return fn;
        }

        internal static void BindDynamic(Func<string, IntPtr> resolver)
        {
            if (resolver == null) throw new ArgumentNullException(nameof(resolver));
            _jit_entries = Resolve<D_u64_void>(resolver, "xzlua_jit_entries");
            _compiled_calls = Resolve<D_u64_void>(resolver, "xzlua_compiled_calls");
            _cached_calls = Resolve<D_u64_void>(resolver, "xzlua_cached_calls");
            _jit_enabled = Resolve<D_i32_void>(resolver, "xzlua_jit_enabled");
            _layout_count = Resolve<D_layout_count>(resolver, "xzlua_layout_count");
            _bind = Resolve<D_bind>(resolver, "xzlua_bind");
            _set_error = Resolve<D_set_error>(resolver, "xzlua_set_error");
            _enable_scalar = Resolve<D_enable_scalar>(resolver, "xzlua_enable_scalar");
            _defer_names = Resolve<D_defer_names>(resolver, "xzlua_defer_names");
            _catalog_action = Resolve<D_catalog_action>(resolver, "xzlua_catalog_action");
            _set_il2cpp_pcall = Resolve<D_void_ptr>(resolver, "xzlua_set_il2cpp_pcall");
            _probe_abi = Resolve<D_probe_abi>(resolver, "xzlua_probe_abi");
            _try_action = Resolve<D_try_action>(resolver, "xzlua_try_action");
            _learn_route = Resolve<D_learn_route>(resolver, "xzlua_learn_route");
            _learn = Resolve<D_learn>(resolver, "xzlua_learn");
            _bind_event = Resolve<D_bind_event>(resolver, "xzlua_bind_event");
            _layout = Resolve<D_layout>(resolver, "xzlua_layout");
            _field = Resolve<D_field>(resolver, "xzlua_field");
            _publish_class = Resolve<D_publish_class>(resolver, "xzlua_publish_class");
            _index_plan = Resolve<D_index_plan>(resolver, "xzlua_index_plan");
            _inline_vectors = Resolve<D_i32_void>(resolver, "xzlua_inline_vectors");
            _attach = Resolve<D_attach>(resolver, "xzlua_attach");
            _detach = Resolve<D_void_pi_i>(resolver, "xzlua_detach");
            _vector_class = Resolve<D_void_pi_i>(resolver, "xzlua_vector_class");
            _vector_tag = Resolve<D_i32_pi_i>(resolver, "xzlua_vector_tag");
            _write_vector = Resolve<D_write_vector>(resolver, "xzlua_write_vector");
            _read_vector = Resolve<D_read_vector>(resolver, "xzlua_read_vector");
            _wrap_pool_gc = Resolve<D_void_ptr>(resolver, "xzlua_wrap_pool_gc");
            _packed_buffer = Resolve<D_packed_buffer>(resolver, "xzlua_packed_buffer");
            _packed_accessor = Resolve<D_packed_accessor>(resolver, "xzlua_packed_accessor");
            _record = Resolve<D_record>(resolver, "xzlua_record");
            _record_ready = Resolve<D_record_ready>(resolver, "xzlua_record_ready");
            _record_field = Resolve<D_record_field>(resolver, "xzlua_record_field");
            _invalidate_codecs = Resolve<D_void_ptr>(resolver, "xzlua_invalidate_codecs");
            _keep_text = Resolve<D_keep_text>(resolver, "xzlua_keep_text");
            _pool_init = Resolve<D_pool_init>(resolver, "xzlua_pool_init");
            _pool_shutdown = Resolve<D_void_ptr>(resolver, "xzlua_pool_shutdown");
            _pool_add = Resolve<D_i32_pi_i>(resolver, "xzlua_pool_add");
            _pool_get = Resolve<D_i32_pi>(resolver, "xzlua_pool_get");
            _pool_find = Resolve<D_i32_p>(resolver, "xzlua_pool_find");
            _pool_try_push_cached = Resolve<D_i32_p>(resolver, "xzlua_pool_try_push_cached");
            _pool_remove = Resolve<D_i32_pi_i>(resolver, "xzlua_pool_remove");
            _pool_replace = Resolve<D_i32_pi_i>(resolver, "xzlua_pool_replace");
            _pool_mark_cleanup = Resolve<D_void_pi>(resolver, "xzlua_pool_mark_cleanup");
            _pool_clear = Resolve<D_void_ptr>(resolver, "xzlua_pool_clear");
            _pool_trim = Resolve<D_void_ptr>(resolver, "xzlua_pool_trim");
            _retire_slot = Resolve<D_void_pi_i>(resolver, "xzlua_retire_slot");
            _pool_check_next = Resolve<D_pool_check_next>(resolver, "xzlua_pool_check_next");
            _install_import_type = Resolve<D_i32_p>(resolver, "xzlua_install_import_type");
            _types_init = Resolve<D_types_init>(resolver, "xzlua_types_init");
            _types_exclude = Resolve<D_types_exclude>(resolver, "xzlua_types_exclude");
            _find_native_type = Resolve<D_find_native_type>(resolver, "xzlua_find_native_type");
            _push_native_cls = Resolve<D_i32_pi>(resolver, "xzlua_push_native_cls");
            _adopt_native_type = Resolve<D_i32_pi>(resolver, "xzlua_adopt_native_type");
            _type_by_id = Resolve<D_i32_pi>(resolver, "xzlua_type_by_id");
            _intern_shortstr = Resolve<D_intern_shortstr>(resolver, "zlua_fast_intern_shortstr");
            _tbl_get_i32 = Resolve<D_tbl_get_i32>(resolver, "zlua_fast_tbl_get_i32_ts");
            _tbl_set_i32 = Resolve<D_tbl_set_i32>(resolver, "zlua_fast_tbl_set_i32_ts");
            _tbl_get_i64 = Resolve<D_tbl_get_i64>(resolver, "zlua_fast_tbl_get_i64_ts");
            _tbl_set_i64 = Resolve<D_tbl_set_i64>(resolver, "zlua_fast_tbl_set_i64_ts");
            _tbl_get_f64 = Resolve<D_tbl_get_f64>(resolver, "zlua_fast_tbl_get_f64_ts");
            _tbl_set_f64 = Resolve<D_tbl_set_f64>(resolver, "zlua_fast_tbl_set_f64_ts");
            _call_pair = Resolve<D_call_pair>(resolver, "xzlua_call_pair");
            _call_vector = Resolve<D_call_vector>(resolver, "xzlua_call_vector");
            _call_record = Resolve<D_call_record>(resolver, "xzlua_call_record");
            _call_text = Resolve<D_call_text>(resolver, "xzlua_call_text");
            _call_pair_member = Resolve<D_call_pair_member>(resolver, "xzlua_call_pair_member");
            _notify = Resolve<D_notify>(resolver, "xzlua_notify");
            IsBound = true;
        }

        internal static void UnbindDynamic()
        {
            IsBound = false;
            _jit_entries = _compiled_calls = _cached_calls = null;
            _jit_enabled = _inline_vectors = null;
            _layout_count = null;
            _bind = null; _set_error = null; _enable_scalar = null; _defer_names = null; _catalog_action = null;
            _set_il2cpp_pcall = _wrap_pool_gc = _invalidate_codecs = _pool_shutdown = _pool_clear = _pool_trim = null;
            _probe_abi = null; _try_action = null; _learn_route = null; _learn = null; _bind_event = null;
            _layout = null; _field = null; _publish_class = null; _index_plan = null; _attach = null;
            _detach = _vector_class = _retire_slot = null;
            _vector_tag = _pool_add = _pool_remove = _pool_replace = null;
            _write_vector = null; _read_vector = null; _packed_buffer = null; _packed_accessor = null;
            _record = null; _record_ready = null; _record_field = null; _keep_text = null;
            _pool_init = null; _pool_find = _pool_try_push_cached = _install_import_type = null;
            _pool_get = _push_native_cls = _adopt_native_type = _type_by_id = null;
            _pool_mark_cleanup = null; _pool_check_next = null;
            _types_init = null; _types_exclude = null; _find_native_type = null;
            _intern_shortstr = null;
            _tbl_get_i32 = null; _tbl_set_i32 = null; _tbl_get_i64 = null; _tbl_set_i64 = null; _tbl_get_f64 = null; _tbl_set_f64 = null;
            _call_pair = null; _call_vector = null; _call_record = null; _call_text = null; _call_pair_member = null; _notify = null;
        }

        internal static ulong xzlua_jit_entries() => Require(_jit_entries, "xzlua_jit_entries")();
        internal static ulong xzlua_compiled_calls() => Require(_compiled_calls, "xzlua_compiled_calls")();
        internal static ulong xzlua_cached_calls() => Require(_cached_calls, "xzlua_cached_calls")();
        internal static int xzlua_jit_enabled() => Require(_jit_enabled, "xzlua_jit_enabled")();
        internal static ulong xzlua_layout_count(IntPtr state, int kind) => Require(_layout_count, "xzlua_layout_count")(state, kind);
        internal static int xzlua_bind(IntPtr state, int slot, XZScalarCallback callback) => Require(_bind, "xzlua_bind")(state, slot, callback);
        internal static void xzlua_set_error(string message) => Require(_set_error, "xzlua_set_error")(message);
        internal static void xzlua_enable_scalar(IntPtr state, int slot, XZScalarCallback callback) => Require(_enable_scalar, "xzlua_enable_scalar")(state, slot, callback);
        internal static void xzlua_defer_names(IntPtr state, int methods, int count) => Require(_defer_names, "xzlua_defer_names")(state, methods, count);
        internal static int xzlua_catalog_action(IntPtr state, int slot, IntPtr method, NativeSignature kind, out IntPtr error) => Require(_catalog_action, "xzlua_catalog_action")(state, slot, method, kind, out error);
        internal static void xzlua_set_il2cpp_pcall(IntPtr fn) => Require(_set_il2cpp_pcall, "xzlua_set_il2cpp_pcall")(fn);
        internal static int xzlua_probe_abi(uint sentinelObjHandle, uint sentinelTypeHandle, uint sentinelArrayHandle, uint addMethodHandle, uint vecMethodHandle, uint pod12MethodHandle, uint throwMethodHandle, out uint mask) =>
            Require(_probe_abi, "xzlua_probe_abi")(sentinelObjHandle, sentinelTypeHandle, sentinelArrayHandle, addMethodHandle, vecMethodHandle, pod12MethodHandle, throwMethodHandle, out mask);
        internal static int xzlua_try_action(IntPtr state, uint handle, NativeSignature kind, out IntPtr error) => Require(_try_action, "xzlua_try_action")(state, handle, kind, out error);
        internal static void xzlua_learn_route(IntPtr state, int slot, uint handle, int arity, int optional, int value, uint element) => Require(_learn_route, "xzlua_learn_route")(state, slot, handle, arity, optional, value, element);
        internal static int xzlua_learn(IntPtr state, int slot, uint handle, NativeSignature kind, int count, IntPtr record) => Require(_learn, "xzlua_learn")(state, slot, handle, kind, count, record);
        internal static void xzlua_bind_event(IntPtr state, int slot, int offset, uint method) => Require(_bind_event, "xzlua_bind_event")(state, slot, offset, method);
        internal static IntPtr xzlua_layout(IntPtr state, uint typeHandle, int mt, int cls) => Require(_layout, "xzlua_layout")(state, typeHandle, mt, cls);
        internal static void xzlua_field(IntPtr plan, string name, string field, XZElement element, int shared, int writable) => Require(_field, "xzlua_field")(plan, name, field, element, shared, writable);
        internal static void xzlua_publish_class(IntPtr state, IntPtr plan, int methods) => Require(_publish_class, "xzlua_publish_class")(state, plan, methods);
        internal static void xzlua_index_plan(IntPtr plan, XZElement element, int list, int tag, IntPtr record) => Require(_index_plan, "xzlua_index_plan")(plan, element, list, tag, record);
        internal static int xzlua_inline_vectors() => Require(_inline_vectors, "xzlua_inline_vectors")();
        internal static void xzlua_attach(IntPtr state, IntPtr plan, uint handle, int key) => Require(_attach, "xzlua_attach")(state, plan, handle, key);
        internal static void xzlua_detach(IntPtr state, int index, int finalizing) => Require(_detach, "xzlua_detach")(state, index, finalizing);
        internal static void xzlua_vector_class(IntPtr state, int cls, int dimensions) => Require(_vector_class, "xzlua_vector_class")(state, cls, dimensions);
        internal static int xzlua_vector_tag(IntPtr state, int reference, int dimensions) => Require(_vector_tag, "xzlua_vector_tag")(state, reference, dimensions);
        internal static int xzlua_write_vector(IntPtr state, int index, int tag, float x, float y, float z) => Require(_write_vector, "xzlua_write_vector")(state, index, tag, x, y, z);
        internal static int xzlua_read_vector(IntPtr state, int index, int dimensions, out float x, out float y, out float z) => Require(_read_vector, "xzlua_read_vector")(state, index, dimensions, out x, out y, out z);
        internal static void xzlua_wrap_pool_gc(IntPtr state) => Require(_wrap_pool_gc, "xzlua_wrap_pool_gc")(state);
        internal static IntPtr xzlua_packed_buffer(IntPtr state, int index, int reference, int size) => Require(_packed_buffer, "xzlua_packed_buffer")(state, index, reference, size);
        internal static void xzlua_packed_accessor(IntPtr state, int mt, int offset, int size, XZElement kind, int write) => Require(_packed_accessor, "xzlua_packed_accessor")(state, mt, offset, size, kind, write);
        internal static IntPtr xzlua_record(IntPtr state, uint typeHandle, string a, string b, string c, int floatHfa) => Require(_record, "xzlua_record")(state, typeHandle, a, b, c, floatHfa);
        internal static void xzlua_record_ready(IntPtr state, IntPtr record, int reference) => Require(_record_ready, "xzlua_record_ready")(state, record, reference);
        internal static void xzlua_record_field(IntPtr state, IntPtr layout, IntPtr record, string name) => Require(_record_field, "xzlua_record_field")(state, layout, record, name);
        internal static void xzlua_invalidate_codecs(IntPtr state) => Require(_invalidate_codecs, "xzlua_invalidate_codecs")(state);
        internal static int xzlua_keep_text(IntPtr state, uint handle) => Require(_keep_text, "xzlua_keep_text")(state, handle);
        internal static int xzlua_pool_init(IntPtr state, uint boxHandle, int cacheRef, uint unityTypeHandle) => Require(_pool_init, "xzlua_pool_init")(state, boxHandle, cacheRef, unityTypeHandle);
        internal static void xzlua_pool_shutdown(IntPtr state) => Require(_pool_shutdown, "xzlua_pool_shutdown")(state);
        internal static int xzlua_pool_add(IntPtr state, int trackReverse, int managedCleanup) => Require(_pool_add, "xzlua_pool_add")(state, trackReverse, managedCleanup);
        internal static int xzlua_pool_get(IntPtr state, int index) => Require(_pool_get, "xzlua_pool_get")(state, index);
        internal static int xzlua_pool_find(IntPtr state) => Require(_pool_find, "xzlua_pool_find")(state);
        internal static int xzlua_pool_try_push_cached(IntPtr state) => Require(_pool_try_push_cached, "xzlua_pool_try_push_cached")(state);
        internal static int xzlua_pool_remove(IntPtr state, int index, int collectReverse) => Require(_pool_remove, "xzlua_pool_remove")(state, index, collectReverse);
        internal static int xzlua_pool_replace(IntPtr state, int index, int clearReverse) => Require(_pool_replace, "xzlua_pool_replace")(state, index, clearReverse);
        internal static void xzlua_pool_mark_cleanup(IntPtr state, int index) => Require(_pool_mark_cleanup, "xzlua_pool_mark_cleanup")(state, index);
        internal static void xzlua_pool_clear(IntPtr state) => Require(_pool_clear, "xzlua_pool_clear")(state);
        internal static void xzlua_pool_trim(IntPtr state) => Require(_pool_trim, "xzlua_pool_trim")(state);
        internal static void xzlua_retire_slot(IntPtr state, int cacheRef, int slot) => Require(_retire_slot, "xzlua_retire_slot")(state, cacheRef, slot);
        internal static int xzlua_pool_check_next(IntPtr state, int checkPos, int maxCheck, out int nextPos, out int scanned) => Require(_pool_check_next, "xzlua_pool_check_next")(state, checkPos, maxCheck, out nextPos, out scanned);
        internal static int xzlua_install_import_type(IntPtr state) => Require(_install_import_type, "xzlua_install_import_type")(state);
        internal static int xzlua_types_init(IntPtr state, IntPtr objectTypeHandle, IntPtr runtimeTypeClassHandle, string primaryAssembly, int freshStrings) => Require(_types_init, "xzlua_types_init")(state, objectTypeHandle, runtimeTypeClassHandle, primaryAssembly, freshStrings);
        internal static void xzlua_types_exclude(IntPtr state, IntPtr runtimeTypeHandle) => Require(_types_exclude, "xzlua_types_exclude")(state, runtimeTypeHandle);
        internal static int xzlua_find_native_type(IntPtr state, IntPtr runtimeTypeHandle, int allowCreate, out IntPtr layout) => Require(_find_native_type, "xzlua_find_native_type")(state, runtimeTypeHandle, allowCreate, out layout);
        internal static int xzlua_push_native_cls(IntPtr state, int typeId) => Require(_push_native_cls, "xzlua_push_native_cls")(state, typeId);
        internal static int xzlua_adopt_native_type(IntPtr state, int typeId) => Require(_adopt_native_type, "xzlua_adopt_native_type")(state, typeId);
        internal static int xzlua_type_by_id(IntPtr state, int typeId) => Require(_type_by_id, "xzlua_type_by_id")(state, typeId);
        internal static IntPtr zlua_fast_intern_shortstr(IntPtr state, byte[] key, UIntPtr length, int root, int index) => Require(_intern_shortstr, "zlua_fast_intern_shortstr")(state, key, length, root, index);
        internal static int zlua_fast_tbl_get_i32_ts(IntPtr state, int id, IntPtr key, out int value) => Require(_tbl_get_i32, "zlua_fast_tbl_get_i32_ts")(state, id, key, out value);
        internal static int zlua_fast_tbl_set_i32_ts(IntPtr state, int id, IntPtr key, int value) => Require(_tbl_set_i32, "zlua_fast_tbl_set_i32_ts")(state, id, key, value);
        internal static int zlua_fast_tbl_get_i64_ts(IntPtr state, int id, IntPtr key, out long value) => Require(_tbl_get_i64, "zlua_fast_tbl_get_i64_ts")(state, id, key, out value);
        internal static int zlua_fast_tbl_set_i64_ts(IntPtr state, int id, IntPtr key, long value) => Require(_tbl_set_i64, "zlua_fast_tbl_set_i64_ts")(state, id, key, value);
        internal static int zlua_fast_tbl_get_f64_ts(IntPtr state, int id, IntPtr key, out double value) => Require(_tbl_get_f64, "zlua_fast_tbl_get_f64_ts")(state, id, key, out value);
        internal static int zlua_fast_tbl_set_f64_ts(IntPtr state, int id, IntPtr key, double value) => Require(_tbl_set_f64, "zlua_fast_tbl_set_f64_ts")(state, id, key, value);
        internal static int xzlua_call_pair(IntPtr state, int err, int func, int a, int b, out int result) => Require(_call_pair, "xzlua_call_pair")(state, err, func, a, b, out result);
        internal static int xzlua_call_vector(IntPtr state, int err, int func, int tag, ref Vector3 input, out Vector3 result) => Require(_call_vector, "xzlua_call_vector")(state, err, func, tag, ref input, out result);
        internal static int xzlua_call_record(IntPtr state, int err, int func, IntPtr record, ref Vector3 input, out Vector3 result) => Require(_call_record, "xzlua_call_record")(state, err, func, record, ref input, out result);
        internal static int xzlua_call_text(IntPtr state, int err, int fn, IntPtr key, out int result) => Require(_call_text, "xzlua_call_text")(state, err, fn, key, out result);
        internal static int xzlua_call_pair_member(IntPtr state, int err, int fn, IntPtr key, int a, int b, out int result) => Require(_call_pair_member, "xzlua_call_pair_member")(state, err, fn, key, a, b, out result);
        internal static int xzlua_notify(IntPtr state, int err, int fn, int arg) => Require(_notify, "xzlua_notify")(state, err, fn, arg);
#endif
    }
}
