using System;
using System.Globalization;
using System.Runtime.CompilerServices;
using UnityEngine;
using XLua;
using Lua = XLua.LuaDLL.Lua;

namespace XZControl
{
    // Record the managed argument separately from the value marshalled back to Lua.
    [LuaCallCSharp]
    public sealed class ParityTarget
    {
        public static int Calls, FailAt;
        public static int Step(int x, int by)
        {
            if (++Calls == FailAt) throw new InvalidOperationException("parity-once");
            return unchecked(x + by);
        }
        public int Field;
        public int Property { get; set; }
        public float Single;
        public double Wide;
        public int Hits;
        public string Observed;
        public int I32(int x) { ++Hits; Observed = x.ToString(CultureInfo.InvariantCulture); return x; }
        public uint U32(uint x) { ++Hits; Observed = x.ToString(CultureInfo.InvariantCulture); return x; }
        public long I64(long x) { ++Hits; Observed = x.ToString(CultureInfo.InvariantCulture); return x; }
        public ulong U64(ulong x) { ++Hits; Observed = x.ToString(CultureInfo.InvariantCulture); return x; }
        public float F32(float x)
        {
            ++Hits;
            Observed = float.IsNaN(x) ? "nan" : BitConverter.ToInt32(BitConverter.GetBytes(x), 0).ToString("X8");
            return x;
        }
        public double F64(double x)
        {
            ++Hits;
            Observed = double.IsNaN(x) ? "nan" : BitConverter.DoubleToInt64Bits(x).ToString("X16");
            return x;
        }
        public int Route(int x) { ++Hits; Observed = "int"; return x; }
        public int Route(string x) { ++Hits; Observed = "string"; return x?.Length ?? -1; }
        public int First(params int[] xs) => xs[0];
        public int Output(int x, out int result) { result = unchecked(x*2); return unchecked(x+1); }
        public int Once(int x)
        {
            ++Hits;
            if (x < 0) throw new InvalidOperationException("parity-once");
            return x;
        }
    }

    public static class ParityProbe
    {
        static void Emit(string id, string result, string expected) =>
            Debug.Log("XZCASE|" + id + "|" + result + "|" + expected);

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void Exercise(LuaEnv env)
        {
            env.Global.Set("actor", new Actor());
            env.Global.Set("target", new ParityTarget());
            var script = Resources.Load<TextAsset>("Parity").text;
            string rows = (string)env.DoString(script, "parity")[0];
            foreach (var row in rows.Split('\n')) Debug.Log("XZCASE|" + row);

            env.StrictParams = true;
            try
            {
                bool rejected = (bool)env.DoString("return not pcall(function() target:First('17') end)")[0];
                Emit("params.strict", rejected.ToString(), "True");
            }
            finally { env.StrictParams = false; }
            int References() => Convert.ToInt32(env.DoString("return parity_refs()")[0]);
            int before = References();
            using (var token = env.Global.Get<LuaTable>("parity_token"))
            {
                Emit("ref.identity", token.Get<int>("id").ToString(), "41");
                Emit("ref.held", (References()-before).ToString(), "1");
            }
            env.Tick();
            Emit("ref.released", (References()-before).ToString(), "0");
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        public static void Run()
        {
            try
            {
                Application.SetStackTraceLogType(LogType.Log, StackTraceLogType.None);
                long typed = XZDiagnostics.Typed, reflected = XZDiagnostics.Reflected;
                int jit = 0;
                ulong entries = 0, compiled = 0, cached = 0;
#if XZLUA_VM
                jit = XZDiagnostics.xzlua_jit_enabled();
                entries = XZDiagnostics.xzlua_jit_entries();
                compiled = XZDiagnostics.xzlua_compiled_calls();
                cached = XZDiagnostics.xzlua_cached_calls();
#endif
                var env = new LuaEnv();
                int top = Lua.lua_gettop(BindingChecks.State(env));
                Exercise(env);
                env.FullGc();
                GC.Collect();
                GC.WaitForPendingFinalizers();
                env.Tick();
                Emit("stack.delta", (Lua.lua_gettop(BindingChecks.State(env))-top).ToString(), "0");
                env.Dispose();
#if XZLUA_VM
                entries = XZDiagnostics.xzlua_jit_entries()-entries;
                compiled = XZDiagnostics.xzlua_compiled_calls()-compiled;
                cached = XZDiagnostics.xzlua_cached_calls()-cached;
#endif
                Debug.Log($"XZPARITY|{Application.unityVersion}|{Application.isEditor}|{DelegateBridge.Gen_Flag}|{jit}|{entries}|{compiled}|{cached}|{XZDiagnostics.Typed-typed}|{XZDiagnostics.Reflected-reflected}");
                BindingChecks.Run();
                Debug.Log("XZRESULT|parity-ok");
            }
            catch (Exception e) { Debug.LogError("XZFAIL|" + e); }
#if !UNITY_EDITOR
            Application.Quit();
#endif
        }
    }
}
