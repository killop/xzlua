using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using UnityEngine;
using UnityEngine.Scripting;
using Debug = UnityEngine.Debug;
#if XZ_CURRENT
using ZLua;
#else
using XLua;
#endif

namespace XZFrameTime
{
#if !XZ_CURRENT
    public static class FrameTimeConfig
    {
        [LuaCallCSharp]
        public static List<Type> LuaCallCSharp = new List<Type>
        {
            typeof(Vector3),
            typeof(List<Vector3>),
            typeof(Dictionary<string, int>),
            typeof(FrameWorld),
            typeof(FrameUnit),
            typeof(TransientActor),
        };

        [CSharpCallLua]
        public static List<Type> CSharpCallLua = new List<Type>
        {
            typeof(Func<int, int>),
            typeof(Func<int>),
            typeof(Action<int>),
        };
    }
#endif

#if !XZ_CURRENT
    [LuaCallCSharp]
#endif
    [Preserve]
    public sealed class FrameUnit
    {
        public int Hp = 10000;
        public int MaxHp = 10000;
        public int Atk = 180;
        public int Def = 45;
        public int CritPct { get; set; } = 25;

        [Preserve]
        public FrameUnit() { }

        [Preserve]
        public int ApplyDamage(int dmg)
        {
            Hp -= dmg;
            if (Hp < 100) Hp = MaxHp;
            return Hp;
        }
    }

#if !XZ_CURRENT
    [LuaCallCSharp]
#endif
    [Preserve]
    public sealed class TransientActor
    {
        public int Id;
        public int State;
        [Preserve] public TransientActor() { }
        [Preserve] public void Step(int delta) { State += delta; }
    }

#if !XZ_CURRENT
    [LuaCallCSharp]
#endif
    [Preserve]
    public sealed class FrameWorld
    {
        public List<Vector3> EcsPos;
        public List<Vector3> EcsVel;
        public Dictionary<string, int> Buffs;
        public FrameUnit Attacker;
        public FrameUnit Defender;
        public int TickCount;
        public event Action<int> OnWave;

        [Preserve]
        public FrameWorld()
        {
            EcsPos = new List<Vector3>(500);
            EcsVel = new List<Vector3>(500);
            for (int i = 0; i < 500; ++i)
            {
                EcsPos.Add(new Vector3(i * 0.1f, i * 0.2f, i * 0.3f));
                EcsVel.Add(new Vector3(0.01f, 0.02f, 0.03f));
            }
            Buffs = new Dictionary<string, int>
            {
                ["hp"] = 500, ["mp"] = 250, ["atk"] = 88, ["def"] = 35
            };
            Attacker = new FrameUnit { Hp = 10000, MaxHp = 10000, Atk = 220, Def = 50, CritPct = 25 };
            Defender = new FrameUnit { Hp = 10000, MaxHp = 10000, Atk = 150, Def = 60, CritPct = 10 };
        }

        [Preserve] public int Overload(int a) => a + 1;
        [Preserve] public int Overload(string s) => s.Length;
        [Preserve] public void FireWave(int n) => OnWave?.Invoke(n);

        [Preserve]
        public static void EnsureAot()
        {
            var w = new FrameWorld();
            w.EcsPos[0] = w.EcsPos[0] + w.EcsVel[0];
            _ = w.Buffs["hp"];
            _ = w.Attacker.CritPct;
            w.Attacker.CritPct = 25;
            _ = w.Defender.ApplyDamage(10);
            _ = w.Overload(1) + w.Overload("a");
            Action<int> cb = x => { };
            w.OnWave += cb;
            w.FireWave(1);
            w.OnWave -= cb;
            var a = new TransientActor();
            a.Step(1);
        }
    }

    public static class FrameTimeProbe
    {
        const int WarmupFrames = 120;
        const int MeasureFrames = 1200;
        const int BurstInterval = 200;
        const int BurstCount = 200;

#if !UNITY_EDITOR
        [DllImport("__Internal", CallingConvention = CallingConvention.Cdecl)]
        static extern void GC_get_heap_usage_safe(IntPtr heap, IntPtr free, IntPtr unmapped,
                                                  IntPtr since, out ulong total);
#endif

        static long TotalAllocated()
        {
#if UNITY_EDITOR
            return 0;
#else
            GC_get_heap_usage_safe(IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, out ulong total);
            return checked((long)total);
#endif
        }

        static double Percentile(long[] sorted, double p)
        {
            if (sorted.Length == 0) return 0;
            double idx = (sorted.Length - 1) * p;
            int lo = (int)Math.Floor(idx);
            int hi = (int)Math.Ceiling(idx);
            if (lo == hi) return sorted[lo];
            double frac = idx - lo;
            return sorted[lo] * (1.0 - frac) + sorted[hi] * frac;
        }

        static string BuildLua(bool zlua)
        {
            string header = zlua
                ? @"
local World = CSharp['Assembly-CSharp']['XZFrameTime.FrameWorld']
local Actor = CSharp['Assembly-CSharp']['XZFrameTime.TransientActor']
local Vector3 = CSharp['UnityEngine.CoreModule']['UnityEngine.Vector3']
"
                : @"
local World = CS.XZFrameTime.FrameWorld
local Actor = CS.XZFrameTime.TransientActor
local Vector3 = CS.UnityEngine.Vector3
";
            string ecsStep = zlua
                ? "ecsPos:set_Item(i, Vector3.op_Addition(ecsPos:get_Item(i), ecsVel:get_Item(i)))"
                : "ecsPos[i] = ecsPos[i] + ecsVel[i]";
            string addEvt = zlua ? "world:add_OnWave(onWave)" : "world:OnWave('+', onWave)";
            string remEvt = zlua ? "world:remove_OnWave(onWave)" : "world:OnWave('-', onWave)";
            string footer = zlua
                ? @"
return {
    step_frame = step_frame,
    cleanup = cleanup,
    lua_kb = lua_kb,
}
"
                : "";

            return header + @"
local world = World()
local ecsPos = world.EcsPos
local ecsVel = world.EcsVel
local buffs = world.Buffs
local atk = world.Attacker
local def = world.Defender
local waveSum = 0
local function onWave(v) waveSum = waveSum + v end
" + addEvt + @"

function step_frame(frameIdx)
    -- 1. 500-entity ECS Vector3 update
    for i = 0, 499 do
        " + ecsStep + @"
    end
    -- 2. 100-iteration RPG combat + overload + dict mix
    local acc = 0
    for i = 1, 100 do
        local bonus = buffs:get_Item('atk')
        local raw = atk.Atk + bonus - def.Def
        if (i % 4) == 0 then
            raw = raw + atk.CritPct
        end
        acc = acc + def:ApplyDamage(raw) + world:Overload(i)
    end
    world:FireWave(1)
    -- 3. Periodic transient C# + Lua object burst (simulates wave spawn / UI toggle)
    local burstCount = (frameIdx > 0 and (frameIdx % 200) == 0) and 200 or 0
    if burstCount > 0 then
        local scratch = {}
        for j = 1, burstCount do
            local a = Actor()
            a.Id = frameIdx + j
            a:Step(j)
            scratch[j] = { id = a.Id, state = a.State }
        end
        acc = acc + scratch[burstCount].state
        scratch = nil
    end
    -- Incremental Lua GC slice per frame (matches production game loop budget)
    collectgarbage('step', 4)
    return acc + waveSum
end

function cleanup()
    " + remEvt + @"
    return waveSum
end

function lua_kb()
    return math.floor(collectgarbage('count') + 0.5)
end
" + footer;
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static string RunSession(
#if !XZ_CURRENT
            LuaEnv env
#endif
        )
        {
            var frameTicks = new long[MeasureFrames];
            var steadyTicks = new List<long>(MeasureFrames);
            var burstTicks = new List<long>(16);
            var frameAlloc = new long[MeasureFrames];
            var frameGc = new int[MeasureFrames];
            var luaKb = new int[MeasureFrames];

            long checksum = 0;
            int finalWaves = 0;
            uint abiMask = 0;

#if XZ_CURRENT
            LuaAppDomain.Initialize(key => key == "ft" ? BuildLua(true) : null);
            var step = LuaAppDomain.GetFunction<Func<int, int>>("ft", "step_frame");
            var cleanup = LuaAppDomain.GetFunction<Func<int>>("ft", "cleanup");
            var getKb = LuaAppDomain.GetFunction<Func<int>>("ft", "lua_kb");
            Action tick = () => { };
#else
            env.DoString(BuildLua(false));
            var step = env.Global.Get<Func<int, int>>("step_frame");
            var cleanup = env.Global.Get<Func<int>>("cleanup");
            var getKb = env.Global.Get<Func<int>>("lua_kb");
            Action tick = () => env.Tick();
#if !UNITY_EDITOR && ENABLE_IL2CPP
            var diag = typeof(LuaEnv).Assembly.GetType("XLua.XZDiagnostics");
            var maskProp = diag?.GetProperty("NativeAbiMask");
            if (maskProp != null) abiMask = (uint)maskProp.GetValue(null);
#endif
#endif

            // Warmup steady + burst paths before starting timer.
            for (int w = 0; w < WarmupFrames; ++w)
            {
                step(w == WarmupFrames / 2 ? BurstInterval : -(w + 1));
                tick();
            }
            GC.Collect();
            GC.WaitForPendingFinalizers();
            tick();

            long steadyAllocMax = 0;
            long steadyAllocTotal = 0;
            long burstAllocTotal = 0;
            int totalGcCollections = 0;
            long maxGcPauseTicks = 0;
            long freq = Stopwatch.Frequency;

            for (int f = 0; f < MeasureFrames; ++f)
            {
                int frameNum = f + 1;
                bool isBurst = (frameNum % BurstInterval) == 0;
                int gcBefore = GC.CollectionCount(0);
                long allocBefore = TotalAllocated();
                long t0 = Stopwatch.GetTimestamp();

                checksum += step(frameNum);
                tick();

                long dt = Stopwatch.GetTimestamp() - t0;
                long allocDelta = TotalAllocated() - allocBefore;
                int gcDelta = GC.CollectionCount(0) - gcBefore;

                frameTicks[f] = dt;
                frameAlloc[f] = allocDelta;
                frameGc[f] = gcDelta;
                luaKb[f] = getKb();

                if (!isBurst)
                {
                    steadyTicks.Add(dt);
                    steadyAllocTotal += allocDelta;
                    if (allocDelta > steadyAllocMax) steadyAllocMax = allocDelta;
                }
                else
                {
                    burstTicks.Add(dt);
                    burstAllocTotal += allocDelta;
                }
                if (gcDelta > 0)
                {
                    totalGcCollections += gcDelta;
                    if (dt > maxGcPauseTicks) maxGcPauseTicks = dt;
                }
            }

            finalWaves = cleanup();

            var sortedAll = (long[])frameTicks.Clone();
            Array.Sort(sortedAll);
            var sortedSteady = steadyTicks.ToArray();
            Array.Sort(sortedSteady);

            double toMs = 1000.0 / freq;
            double sumAll = 0;
            for (int i = 0; i < sortedAll.Length; ++i) sumAll += sortedAll[i];
            int minKb = int.MaxValue, maxKb = 0;
            for (int i = 0; i < luaKb.Length; ++i)
            {
                if (luaKb[i] < minKb) minKb = luaKb[i];
                if (luaKb[i] > maxKb) maxKb = luaKb[i];
            }

            double p50 = Percentile(sortedAll, 0.50) * toMs;
            double p90 = Percentile(sortedAll, 0.90) * toMs;
            double p95 = Percentile(sortedAll, 0.95) * toMs;
            double p99 = Percentile(sortedAll, 0.99) * toMs;
            double p999 = Percentile(sortedAll, 0.999) * toMs;
            double maxMs = sortedAll[sortedAll.Length - 1] * toMs;
            double meanMs = (sumAll / sortedAll.Length) * toMs;
            double steadyP50 = Percentile(sortedSteady, 0.50) * toMs;
            double steadyP99 = Percentile(sortedSteady, 0.99) * toMs;
            double gcMaxMs = maxGcPauseTicks * toMs;

            return string.Format(CultureInfo.InvariantCulture,
                "XZFT|summary|{0}|{1:F4}|{2:F4}|{3:F4}|{4:F4}|{5:F4}|{6:F4}|{7:F4}|{8:F4}|{9:F4}|{10}|{11}|{12}|{13}|{14:F4}|{15}|{16}|{17}|{18}|{19}",
                MeasureFrames, p50, p90, p95, p99, p999, maxMs, meanMs,
                steadyP50, steadyP99, steadyAllocMax, steadyAllocTotal, burstAllocTotal,
                totalGcCollections, gcMaxMs, minKb, maxKb, checksum, finalWaves, abiMask);
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        public static void Run()
        {
            try
            {
                Application.SetStackTraceLogType(LogType.Log, StackTraceLogType.None);
                FrameWorld.EnsureAot();
#if XZ_CURRENT
                string summary = RunSession();
#else
                var env = new LuaEnv();
                string summary = RunSession(env);
                env.FullGc();
                GC.Collect();
                GC.WaitForPendingFinalizers();
                env.Tick();
                env.FullGc();
                GC.Collect();
                env.Tick();
                env.Dispose();
#endif
                Debug.Log(summary);
                Debug.Log("XZRESULT|frametime-ok");
            }
            catch (Exception e)
            {
                Debug.LogError("XZFAIL|" + e);
#if UNITY_EDITOR
                throw;
#else
                Application.Quit(1);
                return;
#endif
            }
#if !UNITY_EDITOR
            Application.Quit(0);
#endif
        }
    }
}
