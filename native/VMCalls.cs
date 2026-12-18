#if ENABLE_IL2CPP && ((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX || UNITY_STANDALONE_LINUX || UNITY_ANDROID || UNITY_IOS || UNITY_PS5) && UNITY_2022_3_OR_NEWER && (!UNITY_2023_1_OR_NEWER || XZLUA_FORCE_NATIVE_ABI) && !UNITY_EDITOR && !HOTFIX_ENABLE
#define XZLUA_NATIVE_SUPPORTED
#endif
using System;
using System.Runtime.InteropServices;
using System.Runtime.CompilerServices;
using UnityEngine;
using LuaAPI = XLua.LuaDLL.Lua;

namespace XLua
{
    internal sealed partial class EventPlan
    {
        LuaDLL.lua_CSFunction fallback;
        Type handlerType;
        int offset;

        internal LuaDLL.lua_CSFunction Wrap(int offset, Type handlerType, LuaDLL.lua_CSFunction fallback)
        {
            this.offset = offset;
            this.handlerType = handlerType;
            this.fallback = fallback;
            return Call;
        }

        int Call(IntPtr state) => fallback(state);

#if XZLUA_NATIVE_SUPPORTED
        [DllImport(XZNativeLib.Name)]
        static extern void xzlua_bind_event(IntPtr state, int slot, int offset, uint method);
        static readonly System.Reflection.MethodInfo dispatch =
            typeof(EventPlan).GetMethod(nameof(Dispatch), System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Static);

        internal void Register(IntPtr state, int slot) => Register(state,slot,offset);

        internal static void Register(IntPtr state, int slot, int offset)
        {
            if (dispatch == null) return;
            var handle = GCHandle.Alloc(dispatch);
            try
            {
                if (ObjectTranslator.TryGCHandleToUInt32(handle, out uint raw))
                    xzlua_bind_event(state,slot,offset,raw);
            }
            finally { handle.Free(); }
        }

        // The slot and the weak bridge are owned by this environment. A zero
        // result permits the normal caster only before entering the accessor.
        [UnityEngine.Scripting.Preserve]
        static int Dispatch(IntPtr global, int slot, int index, int token, object expected)
        {
            var translator = ObjectTranslatorPool.Instance.FindGlobal(global);
            if (translator == null || !(translator.GetFixCSFunction(slot).Target is EventPlan plan) ||
                (token > 0 ? plan.attach : plan.detach) == null) return 0;
            var handler = translator.BoundHandler(Math.Abs(token),plan.handlerType,out var listener);
            if (handler == null) return 0;
            object owner = null;
            WeakReference publisher = null;
            if (plan.offset != 0)
            {
                owner = translator.objects.Get(index);
                if (owner == null || owner is RawObject ||
                    (expected != null && !ReferenceEquals(owner,expected))) return 0;
                publisher = translator.objects.Publisher(index);
            }
            plan.Apply(owner,handler,token > 0,false,publisher,listener);
            return 1;
        }
#endif
    }

    public partial class ObjectTranslator
    {
#if XZLUA_NATIVE_SUPPORTED
        partial void RegisterEvent(IntPtr state, int index, int offset)
        {
            if (allowNativeCalls) EventPlan.Register(state,index,offset);
        }
#endif
        internal void RegisterEventPlan(IntPtr state, int index, object target)
        {
#if XZLUA_NATIVE_SUPPORTED
            if (allowNativeCalls && target is EventPlan events)
                events.Register(state, index);
#endif
        }
        internal object PooledObject(int index)
        {
            object value = objects.Get(index);
            return value is RawObject raw ? raw.Target : value;
        }

        internal Delegate BoundHandler(int reference, Type type, out WeakReference listener)
        {
            if (delegate_bridges.TryGetValue(reference, out var weak) &&
                weak.Target is DelegateBridgeBase bridge && bridge.TryGetDelegate(type, out var handler))
            {
                listener = bridge.Listener(handler);
                return handler;
            }
            listener = null;
            return null;
        }

        // One bounded, strongly rooted key per environment. Coroutines share
        // the global state. A miss always uses the regular xLua key codec.
        string lastKey;
        IntPtr lastToken;
        internal int InlineVector3 => vector3Tag;

        byte[] keyBytes;
        [DllImport(XZNativeLib.Name)] static extern IntPtr zlua_fast_intern_shortstr(
            IntPtr state, byte[] key, UIntPtr length, int root, int index);

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        internal IntPtr TableKey(IntPtr state, string key) =>
            !AllowFastVm ? IntPtr.Zero : ReferenceEquals(lastKey,key) ? lastToken : InternKey(state,key);

        IntPtr InternKey(IntPtr state, string key)
        {
            if (!CanReuse(key)) return IntPtr.Zero;
            // Pass a byte count, never a UTF-16 length or a NUL-terminated key.
            if (keyBytes == null) keyBytes = new byte[40];
            int bytes = System.Text.Encoding.UTF8.GetBytes(key,0,key.Length,keyBytes,0);
            var token = zlua_fast_intern_shortstr(state,keyBytes,(UIntPtr)bytes,0,0);
            if (token != IntPtr.Zero) { lastToken=token; lastKey=key; }
            return token;
        }
    }

    internal delegate int VmRead<T>(IntPtr state, int id, IntPtr key, out T value);
    internal delegate int VmWrite<T>(IntPtr state, int id, IntPtr key, T value);

    internal static class VmTable<TKey,T>
    {
        internal static readonly bool ExactStringKey = typeof(TKey) == typeof(string);
        internal static readonly VmRead<T> Read;
        internal static readonly VmWrite<T> Write;

        static VmTable()
        {
            // Classify the key once, before the generic string test can box it.
            if (typeof(TKey).IsValueType) return;
            if (typeof(T)==typeof(int))
            {
                Read=(VmRead<T>)(object)(VmRead<int>)VmCalls.zlua_fast_tbl_get_i32_ts;
                Write=(VmWrite<T>)(object)(VmWrite<int>)VmCalls.zlua_fast_tbl_set_i32_ts;
            }
            else if (typeof(T)==typeof(long))
            {
                Read=(VmRead<T>)(object)(VmRead<long>)VmCalls.zlua_fast_tbl_get_i64_ts;
                Write=(VmWrite<T>)(object)(VmWrite<long>)VmCalls.zlua_fast_tbl_set_i64_ts;
            }
            else if (typeof(T)==typeof(double))
            {
                Read=(VmRead<T>)(object)(VmRead<double>)VmCalls.zlua_fast_tbl_get_f64_ts;
                Write=(VmWrite<T>)(object)(VmWrite<double>)VmCalls.zlua_fast_tbl_set_f64_ts;
            }
        }
    }

    internal static class VmPair<A,B,R>
    {
        internal static readonly Func<LuaEnv,int,int,A,B,R> Call =
            typeof(A)==typeof(int) && typeof(B)==typeof(int) && typeof(R)==typeof(int)
            ? (Func<LuaEnv,int,int,A,B,R>)(object)(Func<LuaEnv,int,int,int,int,int>)VmCalls.Pair : null;
    }

    internal delegate bool VectorCall<A,R>(LuaEnv env, int err, int func, A value, out R result);
    internal static class VmVector<A,R>
    {
        internal static readonly VectorCall<A,R> Call =
            typeof(A)==typeof(Vector3) && typeof(R)==typeof(Vector3)
            ? (VectorCall<A,R>)(object)(VectorCall<Vector3,Vector3>)VmCalls.Vector : null;
    }

    [System.ComponentModel.EditorBrowsable(System.ComponentModel.EditorBrowsableState.Never)]
    public static class VmCalls
    {
        [DllImport(XZNativeLib.Name)] internal static extern int zlua_fast_tbl_get_i32_ts(IntPtr state, int id, IntPtr key, out int value);
        [DllImport(XZNativeLib.Name)] internal static extern int zlua_fast_tbl_set_i32_ts(IntPtr state, int id, IntPtr key, int value);
        [DllImport(XZNativeLib.Name)] internal static extern int zlua_fast_tbl_get_i64_ts(IntPtr state, int id, IntPtr key, out long value);
        [DllImport(XZNativeLib.Name)] internal static extern int zlua_fast_tbl_set_i64_ts(IntPtr state, int id, IntPtr key, long value);
        [DllImport(XZNativeLib.Name)] internal static extern int zlua_fast_tbl_get_f64_ts(IntPtr state, int id, IntPtr key, out double value);
        [DllImport(XZNativeLib.Name)] internal static extern int zlua_fast_tbl_set_f64_ts(IntPtr state, int id, IntPtr key, double value);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_call_pair(IntPtr state, int err, int func, int a, int b, out int result);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_call_vector(IntPtr state, int err, int func, int tag, ref Vector3 input, out Vector3 result);

        [DllImport(XZNativeLib.Name)] static extern int xzlua_call_record(IntPtr state, int err, int func, IntPtr record, ref Vector3 input, out Vector3 result);

        // A mismatched return leaves the error handler and the result on the
        // stack. Convert that result once. Never repeat a completed Lua call.
        static T Finish<T>(LuaEnv env, int status)
        {
            var state=env.L;
            int top=LuaAPI.lua_gettop(state)-2;
            if (status != -1) env.ThrowExceptionFromError(top);
            try { env.translator.Get(state,-1,out T result); return result; }
            finally { LuaAPI.lua_settop(state,top); }
        }

        [DllImport(XZNativeLib.Name)] static extern int xzlua_call_text(IntPtr state, int err, int fn, IntPtr key, out int result);
        [DllImport(XZNativeLib.Name)] static extern int xzlua_call_pair_member(IntPtr state, int err, int fn, IntPtr key, int a, int b, out int result);

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public static bool Text(LuaEnv env, int err, int func, string text, out int result)
        {
            if (env.translator.HasCustomCaster(typeof(int))) { result=0; return false; }
            var key=env.translator.TableKey(env.L,text);
            if (key==IntPtr.Zero) { result=0; return false; }
            int status=xzlua_call_text(env.L,err,func,key,out result);
            if (status!=0) result=Finish<int>(env,status);
            return true;
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public static bool Member(LuaEnv env, int table, string name, int a, int b, out int result)
        {
            if (env.translator.HasCustomCaster(typeof(int))) { result=0; return false; }
            var key=env.translator.TableKey(env.L,name);
            if (key==IntPtr.Zero) { result=0; return false; }
            int status=xzlua_call_pair_member(env.L,env.errorFuncRef,table,key,a,b,out result);
            if (status==-2) return false;
            if (status!=0) result=Finish<int>(env,status);
            return true;
        }

        [DllImport(XZNativeLib.Name)] static extern int xzlua_notify(IntPtr state, int err, int fn, int arg);

        public static void Notify(LuaEnv env, int err, int func, int arg)
        {
            if (xzlua_notify(env.L,err,func,arg)!=0)
                env.ThrowExceptionFromError(LuaAPI.lua_gettop(env.L)-2);
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public static bool TryNotify(LuaEnv env, int err, int func, int arg)
        {
            if (!env.translator.AllowFastVm) return false;
            Notify(env,err,func,arg);
            return true;
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public static int Pair(LuaEnv env, int err, int func, int a, int b)
        {
            int status=xzlua_call_pair(env.L,err,func,a,b,out int value);
            return status==0 ? value : Finish<int>(env,status);
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public static bool TryPair(LuaEnv env, int err, int func, int a, int b, out int result)
        {
            if (!env.translator.AllowFastVm || env.translator.HasCustomCaster(typeof(int))) { result=0; return false; }
            result=Pair(env,err,func,a,b);
            return true;
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public static bool Vector(LuaEnv env, int err, int func, Vector3 input, out Vector3 result)
        {
            if (!env.translator.AllowFastVm || env.translator.HasCustomCaster(typeof(Vector3))) { result=default; return false; }
            int tag=env.translator.InlineVector3;
            int status;
            if (tag!=0) status=xzlua_call_vector(env.L,err,func,tag,ref input,out result);
            else
            {
                var record=env.translator.VectorRecord;
                if (record==IntPtr.Zero) { result=default; return false; }
                status=xzlua_call_record(env.L,err,func,record,ref input,out result);
                if (status==-2) { result=default; return false; }
            }
            if (status!=0) result=Finish<Vector3>(env,status);
            return true;
        }
    }
}
