using System;
using System.Reflection;
using System.Runtime.InteropServices;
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

#if ENABLE_IL2CPP && (UNITY_STANDALONE_WIN || UNITY_STANDALONE_OSX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && !UNITY_EDITOR && !HOTFIX_ENABLE
        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        static extern int xzlua_probe_abi(uint sentinelObjHandle, uint sentinelTypeHandle,
            uint sentinelArrayHandle, uint addMethodHandle, uint vecMethodHandle,
            uint pod12MethodHandle, out uint mask);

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
        }

        // Verify IL2CPP runtime symbols, struct/array layouts, MethodInfo offset-0
        // entry and target calling conventions (Win64 sret vs ARM64 HFA/POD12) once
        // per process. Any mismatch cleanly disables native fast paths and falls back
        // to the single managed C# rules without crashing.
        static readonly bool nativeAbiVerified = ProbeNativeAbi();

        static bool ProbeNativeAbi()
        {
            if (IntPtr.Size != 8) return false;
            var probe = new AbiProbeTarget();
            // Reference each sentinel method directly so High stripping retains all bodies.
            var keepAdd = AbiProbeTarget.Add(1, 2);
            var keepVec = probe.StepVec(new Vector3(1f, 2f, 3f));
            var keepPod = probe.StepPod(new AbiPod12 { A = 1, B = 2, C = 3 });
            if (keepAdd != 3 || keepVec.x != 2f || keepPod.A != 2) return false;

            var flags = BindingFlags.DeclaredOnly | BindingFlags.Public;
            var addM = typeof(AbiProbeTarget).GetMethod(nameof(AbiProbeTarget.Add), flags | BindingFlags.Static);
            var vecM = typeof(AbiProbeTarget).GetMethod(nameof(AbiProbeTarget.StepVec), flags | BindingFlags.Instance);
            var podM = typeof(AbiProbeTarget).GetMethod(nameof(AbiProbeTarget.StepPod), flags | BindingFlags.Instance);
            if (addM == null || vecM == null || podM == null) return false;

            var arr = new int[] { 11, 22, 33 };
            GCHandle hObj = default, hType = default, hArr = default, hAdd = default, hVec = default, hPod = default;
            try
            {
                hObj = GCHandle.Alloc(probe);
                hType = GCHandle.Alloc(typeof(AbiProbeTarget));
                hArr = GCHandle.Alloc(arr);
                hAdd = GCHandle.Alloc(addM);
                hVec = GCHandle.Alloc(vecM);
                hPod = GCHandle.Alloc(podM);
                int ok = xzlua_probe_abi(
                    (uint)GCHandle.ToIntPtr(hObj).ToInt32(),
                    (uint)GCHandle.ToIntPtr(hType).ToInt32(),
                    (uint)GCHandle.ToIntPtr(hArr).ToInt32(),
                    (uint)GCHandle.ToIntPtr(hAdd).ToInt32(),
                    (uint)GCHandle.ToIntPtr(hVec).ToInt32(),
                    (uint)GCHandle.ToIntPtr(hPod).ToInt32(),
                    out uint mask);
                XZDiagnostics.NativeAbiMask = mask;
                return ok != 0;
            }
            catch (EntryPointNotFoundException) { return false; }
            catch (DllNotFoundException) { return false; }
            finally
            {
                if (hPod.IsAllocated) hPod.Free();
                if (hVec.IsAllocated) hVec.Free();
                if (hAdd.IsAllocated) hAdd.Free();
                if (hArr.IsAllocated) hArr.Free();
                if (hType.IsAllocated) hType.Free();
                if (hObj.IsAllocated) hObj.Free();
            }
        }

        readonly bool allowNativeCalls = XZRuntimeOptions.EnableNativeFastPath && nativeAbiVerified;
#endif
        static readonly ScalarCallback callback = InvokeScalar;

        [DllImport(XZNativeLib.Name, CallingConvention = CallingConvention.Cdecl)]
        static extern void xzlua_enable_scalar(IntPtr state, int slot, ScalarCallback callback);

        internal static void EnableScalar(IntPtr state, int slot) => xzlua_enable_scalar(state,slot,callback);

        partial void QueryNativeBinding(ref bool active) => active = NativeBinding;

        bool NativeBinding =>
#if ENABLE_IL2CPP && (UNITY_STANDALONE_WIN || UNITY_STANDALONE_OSX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && !UNITY_EDITOR && !HOTFIX_ENABLE
            allowNativeCalls;
#else
            false;
#endif
        [DllImport(XZNativeLib.Name)] static extern void xzlua_defer_names(IntPtr state,int methods,int count);
#if ENABLE_IL2CPP && (UNITY_STANDALONE_WIN || UNITY_STANDALONE_OSX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && !UNITY_EDITOR && !HOTFIX_ENABLE && !XZLUA_REFLECTION_CATALOG && !XZLUA_LEGACY_SLOTS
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
            try { method = Utils.CatalogAction(type,name,top,out argument); }
            catch (EntryPointNotFoundException) { missingCatalogApi = true; return; }
            if (method == IntPtr.Zero || !SignatureCalls.SupportsAction(type,argument)) return;
            var shape = OverloadMethodWrap.NumericAction(argument,argument == null ? null : objectCheckers.GetChecker(argument));
            if (shape == NativeSignature.None) return;
            int status = xzlua_catalog_action(state,index,method,shape,out var error);
            if (status < 0) return;
            if (status > 0) throw new InvalidOperationException(Marshal.PtrToStringUTF8(error));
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

        partial void AttachSlot(int slot, MethodWrap method) =>
            method.AttachSlot(slot,NativeBinding);

        partial void RegisterScalar(IntPtr L, int slot, MethodWrap method)
        {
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
                XZDiagnostics.Selected(true);
                result = plan.Scalar(left, right);
                return 0;
            }
            catch (Exception error)
            {
                result = 0;
                xzlua_set_error(error.Message);
                return 1;
            }
        }
    }
}
