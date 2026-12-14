using System;
using System.Runtime.InteropServices;

namespace XLua
{
    public static partial class XZDiagnostics
    {
        [DllImport("xlua")] public static extern ulong xzlua_jit_entries();
        [DllImport("xlua")] public static extern ulong xzlua_compiled_calls();
        [DllImport("xlua")] public static extern ulong xzlua_cached_calls();
        [DllImport("xlua")] public static extern int xzlua_jit_enabled();
    }

    public partial class ObjectTranslator
    {
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        delegate int ScalarCallback(IntPtr state, int slot, int left, int right, out int result);

        [DllImport("xlua", CallingConvention = CallingConvention.Cdecl)]
        static extern int xzlua_bind(IntPtr state, int slot, ScalarCallback callback);

        [DllImport("xlua", CallingConvention = CallingConvention.Cdecl)]
        static extern void xzlua_set_error(string message);

#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
        readonly bool allowNativeCalls = UnityEngine.Application.unityVersion.StartsWith("2022.3.", StringComparison.Ordinal);
#endif
        static readonly ScalarCallback callback = InvokeScalar;

        [DllImport("xlua", CallingConvention = CallingConvention.Cdecl)]
        static extern void xzlua_enable_scalar(IntPtr state, int slot, ScalarCallback callback);

        internal static void EnableScalar(IntPtr state, int slot) => xzlua_enable_scalar(state,slot,callback);

        partial void RegisterScalar(IntPtr L, int slot, MethodWrap method)
        {
            bool native = false;
#if ENABLE_IL2CPP && UNITY_STANDALONE_WIN && !UNITY_EDITOR && !HOTFIX_ENABLE
            native = allowNativeCalls;
#endif
            bool direct = method.RegisterSlot(L,slot,native);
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
