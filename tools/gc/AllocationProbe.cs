using System;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using UnityEngine;
using Unity.Profiling;
using Bench;
using XLua;
using LuaAPI = XLua.LuaDLL.Lua;

// Only compiled into the disposable Win64 benchmark projects.
public static class AllocationProbe
{
    const int Rounds = 5;
    static object sink;
    static int next;
    static bool events;

#if !UNITY_EDITOR
    // Unity 2022.3.62f2 / Win64 IL2CPP links Boehm into GameAssembly.
    // The last GC_word is a cumulative, process-wide total including reclaimed bytes.
    [DllImport("__Internal", CallingConvention = CallingConvention.Cdecl)]
    static extern void GC_get_heap_usage_safe(IntPtr heap, IntPtr free, IntPtr unmapped,
                                              IntPtr since, out ulong total);

    [StructLayout(LayoutKind.Sequential)]
    struct ProcessMemory
    {
        public uint size, faults;
        public UIntPtr peakWorkingSet, workingSet, peakPaged, paged, peakNonPaged, nonPaged,
                       pagefile, peakPagefile, privateUsage;
    }

    [DllImport("kernel32.dll")]
    static extern IntPtr GetCurrentProcess();

    [DllImport("kernel32.dll")]
    static extern bool K32GetProcessMemoryInfo(IntPtr handle, ref ProcessMemory counters, uint size);

    static ulong PrivateBytes()
    {
        var memory = new ProcessMemory { size = (uint)Marshal.SizeOf<ProcessMemory>() };
        Require(K32GetProcessMemoryInfo(GetCurrentProcess(), ref memory, memory.size), "process counters");
        return memory.privateUsage.ToUInt64();
    }
#endif

    static long Total()
    {
#if UNITY_EDITOR
        return -1; // Mono's thread byte counter failed the allocation control.
#else
        GC_get_heap_usage_safe(IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, out ulong total);
        return checked((long)total);
#endif
    }

    static void Require(bool ok, string message)
    {
        if (!ok) throw new InvalidOperationException(message);
    }

    static void Sample(string id, int n, Action<int> body, bool cold = false)
    {
        if (!cold) { body(n); body(n); }
        int count = cold ? 1 : Rounds;
        var bytes = new long[count];
        var hits = new int[count];
        for (int r = 0; r < count; ++r)
        {
            using var rec = events ? ProfilerRecorder.StartNew(ProfilerCategory.Memory, "GC.Alloc", 16384,
                ProfilerRecorderOptions.CollectOnlyOnCurrentThread) : default;
            long start = Total();
            body(n);
            long end = Total();
            hits[r] = events && rec.Valid ? rec.Count : -1;
            bytes[r] = start < 0 ? -1 : end - start;
        }
        Debug.Log($"XZGC|{id}|{n}|{string.Join(",",bytes)}|{string.Join(",",hits)}");
    }

    // These are batch measurements. Keep even the high-allocation cases below
    // recorder capacity. One iteration of #39 / #59 already visits 1,000 entities.
    static void Row(int id, Action<int> body)
    {
        Require(id == ++next, "out of order GC case " + id);
        int n = id == 38 ? 3 : id == 39 || id == 59 ? 4 : id == 60 ? 128 : 1000;
        Sample(id.ToString(), n, body);
    }

    public static BenchResult Measure(string name, int iterations, Action<int> body,
                                      int rounds = 5, int warmupOverride = -1)
    {
        Row(int.Parse(name.Substring(0, 2)), body);
        return new BenchResult { Name = name };
    }

    static void Calibrate()
    {
        Sample("empty", 1000, n => { for (int i=0; i<n; ++i) sink = null; });
        Sample("single", 1, n => { sink = new byte[1]; });
        Sample("positive", 1000, n => { for (int i=0; i<n; ++i) sink = new byte[64]; });
        // A retained-heap delta cannot pass this test reliably.
        Sample("collected", 1000, n => {
            for (int i=0; i<n; ++i) sink = new byte[64];
            sink = null;
            GC.Collect();
        });
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static void Exercise(LuaEnv env)
    {
        string script = BenchSuite.BuildLuaScript(false);
        Sample("setup", 1, n => env.DoString(script), true);
        Require(env.Global.Get<Func<string>>("bench_check")() == "OK", "core checksum");
        var proxy = env.Global.Get<IBenchLuaProxy>("bench_proxy");
        Require(proxy.Compute(10,5) == 25 && proxy.Score == 100, "proxy");
        GcWorkloads.Core(env);

        // Fresh locals, as in the independent extended speed suite.
        string extra = Resources.Load<TextAsset>("GcExtra").text;
        env.DoString(script.Replace("function bench_check()", extra));
        var advance = env.Global.Get<Func<string>>("gc_advance");
        for (int id=41; id<=60; ++id)
        {
            Require(advance() == id.ToString(), "extended case " + id);
            Row(id, env.Global.Get<Action<int>>("gc_body"));
        }
        Require(advance() == "done", "extended checksums");

        env.DoString("function gc_plus(n) return n+1 end");
        using (var f = env.Global.Get<LuaFunction>("gc_plus"))
        {
            Require(Convert.ToInt32(f.Call(41)[0]) == 42, "dynamic call");
            Sample("dynamic", 1000, n => {
                int sum=0;
                for (int i=0; i<n; ++i) sum += Convert.ToInt32(f.Call(i)[0]);
                Require(sum == n*(n+1)/2, "dynamic sum");
            });
            Sample("typed", 1000, n => {
                int sum=0;
                for (int i=0; i<n; ++i) sum += f.Func<int,int>(i);
                Require(sum == n*(n+1)/2, "typed sum");
            });
        }
    }

#if !UNITY_EDITOR
    static void Drain(LuaEnv env)
    {
        env.FullGc();
        GC.Collect();
        GC.WaitForPendingFinalizers();
        env.Tick();
        env.FullGc();
        GC.Collect();
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static void Soak(LuaEnv env)
    {
        env.DoString(Resources.Load<TextAsset>("GcSoak").text);
        var batch = env.Global.Get<Action<int>>("gc_stress");
        var proxy = env.Global.Get<IBenchLuaProxy>("bench_proxy");
        var refs = env.Global.Get<Func<int,int,int>>("gc_refs");
        int top = LuaAPI.lua_gettop(env.L);
        PrivateBytes();
        // Longer runs extend the interval between reported points. Keep the
        // same collection cadence and reference checks in both schedules.
        bool sustained = Array.IndexOf(Environment.GetCommandLineArgs(), "-gcSoak") >= 0;
        var clock = new System.Diagnostics.Stopwatch();
        long batches = 0;
        for (int k=-1; k<=16; ++k)
        {
            int luaBefore;
            long managedBefore;
            ulong privateBefore;
            long start = clock.ElapsedMilliseconds;
            do
            {
                for (int j=0; j<32; ++j)
                {
                    batch(4096);
                    using (var token = env.Global.Get<LuaTable>("gc_token"))
                    {
                        Require(token.Get<int>("id") == 41 && refs(0,0) == 1, "reference not acquired");
                    }
                    env.Tick();
                    Require(refs(0,0) == 0 && proxy.Compute(j,3) == 2*j+3, "temporary ref or proxy");
                }
                luaBefore = env.Memroy;
                managedBefore = GC.GetTotalMemory(false);
                privateBefore = PrivateBytes();
                Drain(env);
                if (k > 0) batches += 32;
            } while (sustained && k > 0 && clock.ElapsedMilliseconds - start < 18750);
            if (k == 0) clock.Start();
            int stack = LuaAPI.lua_gettop(env.L) - top;
            int retained = refs(0,0);
            Require(stack == 0 && retained == 0, "stack or registry imbalance");
            if (k >= 0)
                Debug.Log($"XZMEM|{k}|{luaBefore}|{managedBefore}|{privateBefore}|{env.Memroy}|{GC.GetTotalMemory(false)}|{PrivateBytes()}|{stack}|{retained}|{batches}|{clock.ElapsedMilliseconds}");
        }
    }
#endif

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    public static void Run()
    {
        try
        {
            next = 0;
            events = Application.isEditor || Debug.isDebugBuild;
            Debug.Log($"XZMODE|{Application.unityVersion}|{Application.isEditor}|{Debug.isDebugBuild}");
            BenchTarget.EnsureAotInstantiations();
            Total();
            Calibrate();
            var env = new LuaEnv();
            Exercise(env);
#if !UNITY_EDITOR
            if (!events)
            {
                Soak(env);
                // Release registry references only after the stress delegates leave scope.
                Drain(env);
            }
#endif
            env.Dispose();
            Require(next == 60, "incomplete GC suite");
            Debug.Log("XZRESULT|gc60-ok");
#if !UNITY_EDITOR
            Application.Quit(0);
#endif
        }
        catch (Exception e)
        {
            Debug.LogError("XZFAIL|" + e);
#if UNITY_EDITOR
            throw;
#else
            Application.Quit(1);
#endif
        }
    }
}
