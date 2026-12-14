using System;
using System.Diagnostics;
using System.Runtime.CompilerServices;
using XLua;
using XZControl;
using UnityEngine;
using Debug = UnityEngine.Debug;

public static class ControlProbe
{
    [Serializable]
    public sealed class Result
    {
        public string unity, runtime, lua, coldTypes, warmTypes, close, coldOverloads, warmOverloads;
        public string setterError, methodError;
        public int topBefore = -1, topAfter = -1;
        public bool warmMatchesCold;
        public long emptyBytes, positiveBytes;
        public int emptyEvents, positiveEvents;
        public int population, coldSum, warmSum, written, integerSignature, fractionalSignature;
        public bool identity, faults, oldInvalid, allocationCounter, allocationEvents;
        public double integerResult, fractionalResult;
        public int returnValue, refValue, outValue, recursive, setCalls, throwCalls, afterError;
        public int typedCall, dynamicCall, events, referenceHeld, referenceDelta;
        public int habRemaining, ahbRemaining, habRemoves, ahbRemoves;
        public int resetHabRemoves = -1, resetAhbRemoves = -1, hostCalls = -1;
        public long coldTicks, frequency;
        public Measurement[] measures;
    }

    [Serializable]
    public sealed class Measurement
    {
        public string name;
        public long ticks, bytes;
        public int runs, answer, gcSamples;
    }

    private static object sink;
    private static Measurement Measure(string name, int runs, Func<int> once)
    {
        for (int i=0; i<16; ++i) once();
        var m = new Measurement { name=name, runs=runs };
        int sum=0;
        // This Unity IL2CPP version has no implementation of the thread byte counter.
        using var samples=Unity.Profiling.ProfilerRecorder.StartNew(
            Unity.Profiling.ProfilerCategory.Memory, "GC.Alloc", 4096,
            Unity.Profiling.ProfilerRecorderOptions.CollectOnlyOnCurrentThread);
#if UNITY_EDITOR
        long before = GC.GetAllocatedBytesForCurrentThread();
#endif
        long start = Stopwatch.GetTimestamp();
        for (int i=0; i<runs; ++i) sum = unchecked(sum + once());
        m.ticks = Stopwatch.GetTimestamp()-start;
#if UNITY_EDITOR
        m.bytes = GC.GetAllocatedBytesForCurrentThread()-before;
#else
        m.bytes = -1;
#endif
        m.gcSamples=samples.Valid ? samples.Count : -1;
        m.answer = sum;
        return m;
    }

    private static string TypePair(object[] r) => r[0].GetType().Name + "/" + r[1].GetType().Name;

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static void Exercise(LuaEnv env, Result r)
    {
        const int N=1000;
        r.population=N;
        var objects = new Actor[N];
        using (var rows=env.NewTable())
        {
            for (int i=0; i<N; ++i)
            {
                objects[i]=new Actor { Position=new Vector3(i+1,2,3) };
                rows.Set(i+1,objects[i]);
            }
            env.Global.Set("population",rows);
        }
        var first=objects[0];
        env.Global.Set("alias",first);
        env.DoString(Resources.Load<TextAsset>("scenario.lua").text,"p0");
        r.lua=env.Global.Get<string>("_VERSION");
        var cold=env.DoString("return observe()");
        r.coldTypes=TypePair(cold);
        r.coldOverloads=first.Signatures.ToString();
        r.integerResult=Convert.ToDouble(cold[0]);
        r.fractionalResult=Convert.ToDouble(cold[1]);
        r.returnValue=Convert.ToInt32(cold[2]);
        r.refValue=Convert.ToInt32(cold[3]);
        r.outValue=Convert.ToInt32(cold[4]);
        r.identity=(bool)cold[5];
        r.recursive=Convert.ToInt32(cold[6]);
        r.integerSignature=first.IntCalls;
        r.fractionalSignature=first.DoubleCalls;
        var positions=env.Global.Get<Func<int,int>>("positions");
        var start=Stopwatch.GetTimestamp();
        r.coldSum=positions(N);
        r.coldTicks=Stopwatch.GetTimestamp()-start;
        for (int i=0; i<N; ++i)
        {
            if (objects[i].Position==new Vector3(i+2,3,4)) ++r.written;
            objects[i].Position=new Vector3(i+1,2,3);
        }
        r.warmSum=positions(N);
        first.Signatures=0;
        var warm=env.DoString("return observe()");
        r.warmTypes=TypePair(warm);
        r.warmMatchesCold=warm.Length==cold.Length;
        for (int i=0; r.warmMatchesCold && i<cold.Length; ++i)
            r.warmMatchesCold=Equals(cold[i], warm[i]);
        r.warmOverloads=first.Signatures.ToString();
#if XZ_UPSTREAM
        r.topBefore=XLua.LuaDLL.Lua.lua_gettop(env.L);
#endif
        var errors=env.DoString("return faults()");
#if XZ_UPSTREAM
        r.topAfter=XLua.LuaDLL.Lua.lua_gettop(env.L);
#endif
        r.setterError=(string)errors[3];
        r.methodError=(string)errors[4];
        r.faults=(bool)errors[0] && (bool)errors[1];
        r.setCalls=first.SetCalls;
        r.throwCalls=first.ThrowCalls;
        r.afterError=Convert.ToInt32(errors[2]);
        int Refs() => Convert.ToInt32(env.DoString("return registry()")[0]);
        int before=Refs();
        using (var token=env.Global.Get<LuaTable>("receipt"))
        {
            if (token.Get<int>("id")!=41) throw new Exception("receipt identity");
            r.referenceHeld=Refs()-before;
        }
        env.Tick();
        r.referenceDelta=Refs()-before;
        var typed=env.Global.Get<Func<int,int>>("plus");
        var scalar=env.Global.Get<Func<int,int>>("scalar");
        var vector=env.Global.Get<Func<int,int>>("vectors");
        var pure=env.Global.Get<Func<int,int>>("pure");
        using (var dyn=env.Global.Get<LuaFunction>("plus"))
        {
            r.typedCall=typed(41);
            r.dynamicCall=Convert.ToInt32(dyn.Call(41)[0]);
            r.measures=new[] {
                Measure("empty",1000,()=>42),
                Measure("allocation",1000,()=>{sink=new byte[64];return 42;}),
                Measure("typed",1000,()=>typed(41)),
                Measure("dynamic",1000,()=>Convert.ToInt32(dyn.Call(41)[0])),
                Measure("pure",32,()=>pure(N)),
                Measure("scalar",32,()=>scalar(N)),
                Measure("vector",32,()=>vector(N)) };
            r.emptyBytes=r.measures[0].bytes;
            r.positiveBytes=r.measures[1].bytes;
            r.emptyEvents=r.measures[0].gcSamples;
            r.positiveEvents=r.measures[1].gcSamples;
            r.allocationCounter=r.positiveBytes>=64000 && r.emptyBytes==0;
            r.allocationEvents=r.positiveEvents>=1000 && r.emptyEvents==0;
            foreach (var m in r.measures)
            {
                if (!r.allocationCounter) m.bytes=-1;
                if (!r.allocationEvents) m.gcSamples=-1;
            }
        }
        env.DoString("alias:Changed('+',onA)");
        first.Raise();
        env.DoString("alias:Changed('-',onA)");
        first.Raise();
        r.events=env.Global.Get<int>("events");
        int hosts=0;
        Action h=()=>++hosts;
        var hab=new Actor();
        var ahb=new Actor();
        env.Global.Set("hab",hab);
        env.Global.Set("ahb",ahb);
        hab.Changed+=h;
        env.DoString("hab:Changed('+',onA); ahb:Changed('+',onA)");
        ahb.Changed+=h;
        env.DoString("hab:Changed('+',onB); ahb:Changed('+',onB)");
        Action a=env.Global.Get<Action>("onA"), b=env.Global.Get<Action>("onB");
        env.Global.Set("pair",a+b);
        env.DoString("hab:Changed('-',pair); ahb:Changed('-',pair)");
        r.habRemaining=hab.Count;
        r.ahbRemaining=ahb.Count;
        r.habRemoves=hab.Removes;
        r.ahbRemoves=ahb.Removes;
#if XZ_CURRENT
#if UNITY_EDITOR
        ZLua.LuaMonoAppDomain.Reset(_=>null);
#else
        ZLua.LuaIl2CppAppDomain.Reset(_=>null);
#endif
        r.resetHabRemoves=hab.Removes;
        r.resetAhbRemoves=ahb.Removes;
        hab.Raise(); ahb.Raise();
        r.hostCalls=hosts;
        try { typed(0); }
        catch (InvalidOperationException) { r.oldInvalid=true; }
#else
        // Upstream has no ZXLua domain reset. Clean up explicitly.
        hab.Clear();
        ahb.Clear();
        env.DoString("pair=nil; hab=nil; ahb=nil; alias=nil; population=nil; collectgarbage('collect')");
#endif
    }

    public static void Run()
    {
        var result=new Result { unity=Application.unityVersion, frequency=Stopwatch.Frequency,
                                runtime=Application.isEditor ? "Editor Mono" : "Win64 IL2CPP" };
        try
        {
            var env=new LuaEnv();
            try { Exercise(env,result); }
            finally
            {
                try
                {
                    env.FullGc();
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    env.Tick();
                    env.Dispose();
                    result.close="ok";
                }
                catch (Exception ex) { result.close=ex.GetType().Name+" "+ex.Message; }
            }
            Debug.Log("XZRESULT|"+JsonUtility.ToJson(result));
            if (!Application.isEditor) Application.Quit(0);
        }
        catch (Exception error)
        {
            Debug.LogError("XZFAIL|"+error);
            if (Application.isEditor) throw;
            Application.Quit(1);
        }
    }

#if !UNITY_EDITOR
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Boot() => Run();
#endif
}
