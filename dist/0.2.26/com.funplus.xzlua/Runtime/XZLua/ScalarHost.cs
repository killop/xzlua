#if ENABLE_IL2CPP && ((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX || UNITY_STANDALONE_LINUX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && (!UNITY_2023_1_OR_NEWER || XZLUA_FORCE_NATIVE_ABI) && !UNITY_EDITOR && !HOTFIX_ENABLE
#define XZLUA_NATIVE_SUPPORTED
#endif
using System;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using UnityEngine;

namespace XLua
{
    internal static class XZNativeLib
    {
#if (UNITY_IPHONE || UNITY_IOS || UNITY_TVOS || UNITY_WEBGL || UNITY_SWITCH || (UNITY_PS5 && !XZLUA_PS5_PRX)) && !UNITY_EDITOR
        internal const string Name = "__Internal";
#else
        internal const string Name = "xlua";
#endif
    }

    public static partial class XZDiagnostics
    {
        [DllImport(XZNativeLib.Name)] public static extern ulong xzlua_jit_entries();
        [DllImport(XZNativeLib.Name)] public static extern ulong xzlua_compiled_calls();
        [DllImport(XZNativeLib.Name)] public static extern ulong xzlua_cached_calls();
        [DllImport(XZNativeLib.Name)] public static extern int xzlua_jit_enabled();
        public static uint NativeAbiMask { get; internal set; }
    }

    public partial class ObjectTranslator
    {
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        delegate int ScalarCallback(IntPtr state, int slot, int left, int right, out int result);

        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        static extern int xzlua_bind(IntPtr state, int slot, ScalarCallback callback);

        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        static extern void xzlua_set_error(string message);

        // Convert an IL2CPP GCHandle to uint32 without silent 64-bit truncation.
        // Unity 2023+/Unity 6 switched Il2CppGCHandle to a 64-bit pointer; any
        // out-of-range handle fails cleanly and falls back to managed C# rules.
        internal static bool TryGCHandleToUInt32(GCHandle handle, out uint raw)
        {
            ulong value = unchecked((ulong)GCHandle.ToIntPtr(handle).ToInt64());
            if (value == 0 || value > uint.MaxValue)
            {
                raw = 0;
                return false;
            }
            raw = (uint)value;
            return true;
        }

#if XZLUA_NATIVE_SUPPORTED
        [DllImport("__Internal", CallingConvention = CallingConvention.Cdecl)]
        static extern IntPtr xzlua_il2cpp_get_pcall();

        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        static extern void xzlua_set_il2cpp_pcall(IntPtr fn);

        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        static extern int xzlua_probe_abi(uint sentinelObjHandle, uint sentinelTypeHandle,
            uint sentinelArrayHandle, uint addMethodHandle, uint vecMethodHandle,
            uint pod12MethodHandle, uint throwMethodHandle, out uint mask);

        [UnityEngine.Scripting.Preserve]
        [StructLayout(LayoutKind.Sequential)]
        struct AbiPod12
        {
            public int A, B, C;
        }

        [UnityEngine.Scripting.Preserve]
        sealed class AbiProbeTarget
        {
            [UnityEngine.Scripting.Preserve] public int Magic = 0x13572468;

            [UnityEngine.Scripting.Preserve]
            public static int Add(int a, int b) => a + b;

            [UnityEngine.Scripting.Preserve]
            public Vector3 StepVec(Vector3 v) => new Vector3(v.x + 1f, v.y + 2f, v.z + 3f);

            [UnityEngine.Scripting.Preserve]
            public AbiPod12 StepPod(AbiPod12 v) => new AbiPod12 { A = v.A + 1, B = v.B + 2, C = v.C + 3 };

            [UnityEngine.Scripting.Preserve]
            public static void ThrowSentinel() => throw new InvalidOperationException("XZLUA_PROBE_EXC");
        }

        // Lazily verify IL2CPP runtime symbols, struct/array layouts, MethodInfo
        // offset-0 entry, target calling conventions, and cross-DSO C++ exception
        // unwinding once per process ONLY when XZRuntimeOptions.EnableNativeFastPath
        // is true. Double-checked lock guarantees single probe under concurrent LuaEnv creation.
        static int nativeAbiState; // 0 = unprobed, 1 = verified, -1 = failed
        static readonly object abiProbeLock = new object();

        static bool EnsureNativeAbiVerified()
        {
            int state = Volatile.Read(ref nativeAbiState);
            if (state != 0) return state > 0;
            lock (abiProbeLock)
            {
                state = Volatile.Read(ref nativeAbiState);
                if (state != 0) return state > 0;
                bool ok = ProbeNativeAbi();
                Volatile.Write(ref nativeAbiState, ok ? 1 : -1);
                return ok;
            }
        }

        static bool ProbeNativeAbi()
        {
            if (IntPtr.Size != 8) return false;
            GCHandle hObj = default, hType = default, hArr = default, hAdd = default, hVec = default, hPod = default, hThrow = default;
            try
            {
                var probe = new AbiProbeTarget();
                // Reference each sentinel method directly so High stripping retains all bodies.
                var keepAdd = AbiProbeTarget.Add(1, 2);
                var keepVec = probe.StepVec(new Vector3(1f, 2f, 3f));
                var keepPod = probe.StepPod(new AbiPod12 { A = 1, B = 2, C = 3 });
                if (keepAdd != 3 || keepVec.x != 2f || keepPod.A != 2) return false;
                bool keptThrow = false;
                try { AbiProbeTarget.ThrowSentinel(); }
                catch (InvalidOperationException) { keptThrow = true; }
                if (!keptThrow) return false;

                var flags = BindingFlags.DeclaredOnly | BindingFlags.Public;
                var addM = typeof(AbiProbeTarget).GetMethod(nameof(AbiProbeTarget.Add), flags | BindingFlags.Static);
                var vecM = typeof(AbiProbeTarget).GetMethod(nameof(AbiProbeTarget.StepVec), flags | BindingFlags.Instance);
                var podM = typeof(AbiProbeTarget).GetMethod(nameof(AbiProbeTarget.StepPod), flags | BindingFlags.Instance);
                var throwM = typeof(AbiProbeTarget).GetMethod(nameof(AbiProbeTarget.ThrowSentinel), flags | BindingFlags.Static);
                if (addM == null || vecM == null || podM == null || throwM == null) return false;

                var arr = new int[] { 11, 22, 33 };
                hObj = GCHandle.Alloc(probe);
                hType = GCHandle.Alloc(typeof(AbiProbeTarget));
                hArr = GCHandle.Alloc(arr);
                hAdd = GCHandle.Alloc(addM);
                hVec = GCHandle.Alloc(vecM);
                hPod = GCHandle.Alloc(podM);
                hThrow = GCHandle.Alloc(throwM);
                if (!TryGCHandleToUInt32(hObj, out uint rawObj) ||
                    !TryGCHandleToUInt32(hType, out uint rawType) ||
                    !TryGCHandleToUInt32(hArr, out uint rawArr) ||
                    !TryGCHandleToUInt32(hAdd, out uint rawAdd) ||
                    !TryGCHandleToUInt32(hVec, out uint rawVec) ||
                    !TryGCHandleToUInt32(hPod, out uint rawPod) ||
                    !TryGCHandleToUInt32(hThrow, out uint rawThrow))
                    return false;

                // Register the in-DSO C++ exception trampoline compiled directly
                // into GameAssembly / libil2cpp BEFORE probing ThrowSentinel() so
                // exception catching executes inside the throwing DSO on all platforms.
                try
                {
                    IntPtr pcall = xzlua_il2cpp_get_pcall();
                    if (pcall != IntPtr.Zero) xzlua_set_il2cpp_pcall(pcall);
                }
                catch (EntryPointNotFoundException) { }
                catch (DllNotFoundException) { }

                int ok = xzlua_probe_abi(rawObj, rawType, rawArr, rawAdd, rawVec, rawPod, rawThrow, out uint mask);
                XZDiagnostics.NativeAbiMask = mask;
                return ok != 0;
            }
            catch (Exception) { return false; }
            finally
            {
                if (hThrow.IsAllocated) hThrow.Free();
                if (hPod.IsAllocated) hPod.Free();
                if (hVec.IsAllocated) hVec.Free();
                if (hAdd.IsAllocated) hAdd.Free();
                if (hArr.IsAllocated) hArr.Free();
                if (hType.IsAllocated) hType.Free();
                if (hObj.IsAllocated) hObj.Free();
            }
        }
#endif

        static byte SnapshotFastFlags()
        {
#if HOTFIX_ENABLE
            return 0;
#else
            if (!XZRuntimeOptions.EnableNativeFastPath) return 0;
#if XZLUA_NATIVE_SUPPORTED
            return EnsureNativeAbiVerified() ? (byte)3 : (byte)1;
#else
            return 1;
#endif
#endif
        }

        byte fastFlags = SnapshotFastFlags();
        internal bool AllowFastVm => (fastFlags & 1) != 0;
#if XZLUA_NATIVE_SUPPORTED
        bool allowNativeCalls => (fastFlags & 2) != 0;
        internal void DisableNativeCalls() => fastFlags &= unchecked((byte)~2);
#endif
        static string StripNativeExceptionPrefix(string msg)
        {
            const string prefix = "c# exception:";
            if (msg != null && msg.StartsWith(prefix, StringComparison.Ordinal))
                return msg.Substring(prefix.Length);
            return msg;
        }
        static readonly ScalarCallback callback = InvokeScalar;

        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        static extern void xzlua_enable_scalar(IntPtr state, int slot, ScalarCallback callback);

        internal static void EnableScalar(IntPtr state, int slot) => xzlua_enable_scalar(state,slot,callback);

        partial void QueryNativeBinding(ref bool active) => active = NativeBinding;

        bool NativeBinding =>
#if XZLUA_NATIVE_SUPPORTED
            allowNativeCalls;
#else
            false;
#endif
        [DllImport(XZNativeLib.Name)] static extern void xzlua_defer_names(IntPtr state,int methods,int count);
#if XZLUA_NATIVE_SUPPORTED && !XZLUA_REFLECTION_CATALOG && !XZLUA_LEGACY_SLOTS
        [DllImport(XZNativeLib.Name)] static extern int xzlua_catalog_action(IntPtr state,int slot,IntPtr method,
                                                                   NativeSignature kind,out IntPtr error);
        bool missingCatalogApi;

        partial void TryNamedAction(IntPtr state,int index,Type type,string name,int top,ref bool invoked)
        {
            if (!NativeBinding || missingCatalogApi || top < 1 || top > 2 ||
                typeof(UnityEngine.Object).IsAssignableFrom(type) ||
                typeof(Delegate).IsAssignableFrom(type) || !PlainReceiver(type)) return;
            IntPtr method;
            Type argument;
            int status;
            IntPtr error;
            try
            {
                method = Utils.CatalogAction(type,name,top,out argument);
                if (method == IntPtr.Zero || !SignatureCalls.SupportsAction(type,argument)) return;
                var shape = OverloadMethodWrap.NumericAction(argument,argument == null ? null : objectCheckers.GetChecker(argument));
                if (shape == NativeSignature.None) return;
                status = xzlua_catalog_action(state,index,method,shape,out error);
            }
            catch (EntryPointNotFoundException) { missingCatalogApi = true; return; }
            catch (DllNotFoundException) { missingCatalogApi = true; return; }
            if (status < 0) return;
            if (status > 0) throw new InvalidOperationException(StripNativeExceptionPrefix(Marshal.PtrToStringUTF8(error)));
            invoked = true;
            XZDiagnostics.Selected(true);
        }
#endif
        partial void EnableDelay(ref bool enabled)
        {
#if !XZLUA_LEGACY_SLOTS && !USE_UNI_LUA
            enabled = NativeBinding;
#endif
        }
        partial void InstallNames(IntPtr state,int methods,int count) =>
            xzlua_defer_names(state,methods,count);

        partial void AttachSlot(int slot, MethodWrap method)
        {
            if (!AllowFastVm) return;
            method.AttachSlot(slot, NativeBinding);
        }

        partial void RegisterScalar(IntPtr L, int slot, MethodWrap method)
        {
            if (!AllowFastVm) return;
            bool direct = method != null && method.RegisterSlot(L,slot,NativeBinding);
            if (xzlua_bind(L,slot,direct ? callback : null) != 1)
                throw new InvalidOperationException("Could not register the method closure");
        }

        [MonoPInvokeCallback(typeof(ScalarCallback))]
        static int InvokeScalar(IntPtr state, int slot, int left, int right, out int result)
        {
            try
            {
                var translator = ObjectTranslatorPool.Instance.Find(state);
                var plan = (MethodWrap)translator.GetFixCSFunction(slot).Target;
                var scalar = plan.Scalar;
                if (scalar == null || !translator.UsesDefaultCodec(typeof(int)))
                    throw new InvalidOperationException("Scalar fast path invalidated by custom codec");
                XZDiagnostics.Selected(true);
                result = scalar(left, right);
                return 0;
            }
            catch (Exception error)
            {
                result = 0;
                xzlua_set_error("c# exception:" + error.Message + ",stack:" + error.StackTrace);
                return 1;
            }
        }
    }
}
