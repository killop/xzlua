using System;
using UnityEngine;
using Clock = System.Diagnostics.Stopwatch;
#if XZ_CURRENT
using ZLua;
#else
using XLua;
#endif

namespace XZControl
{
#if !XZ_CURRENT
    [LuaCallCSharp, GCOptimize]
#endif
    public struct Payload { public int X, Y, Z; }

#if !XZ_CURRENT
    [LuaCallCSharp]
#endif
    public sealed partial class ScaleLeft
    {
        public int Value;
        public int Score { get; set; }
        public Payload Point;
        public int Add(int x) => x+1;
        public int Choose(int x) => 1;
        public int Choose(double x) => 2;
        public Payload Echo(Payload p) => p;
    }

    public static class BindingBench
    {
        const int N = 20000;
        static void Measure(Action<string> run)
        {
            run(@"a=CS.XZControl.ScaleLeft()
                a.Value=1 a.Score=1 p=a.Point p.X=7
                function bench(n,op,expected)
                    local total=0
                    for i=1,n do total=total+op(i) end
                    assert(total==n*expected, tostring(total))
                end");
            void Row(string name, string body, int expected)
            {
                run("op=function(i) " + body + " end");
                string cmd="bench("+N+",op,"+expected+")";
                run(cmd);
                var ticks=new long[5];
                for (int i=0; i<ticks.Length; ++i)
                {
                    run("collectgarbage('collect')");
                    long start=Clock.GetTimestamp();
                    run(cmd);
                    ticks[i]=Clock.GetTimestamp()-start;
                }
                Debug.Log($"XZOP|{name}|{N}|{Clock.Frequency}|{string.Join(",",ticks)}");
            }
            Row("field", "return a.Value", 1);
            Row("property", "return a.Score", 1);
            Row("setField", "a.Value=i return 1", 1);
            Row("setProperty", "a.Score=i return 1", 1);
            run("assert(a.Value==20000 and a.Score==20000)");
            Row("method", "return a:Add(1)", 2);
            run("cached=a.Add");
            Row("cached", "return cached(a,1)", 2);
            Row("overload", "return a:Choose(1)", 1);
            Row("packed", "return a:Echo(p).X", 7);
            Row("optional", "return a:Spread(4)", 11);
            Row("ranked", "return a:Spread(1,2,3)", 3);
            Row("params", "return a:Spread('a',1,2,3)", 102);
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        public static void Run()
        {
            try
            {
                Application.SetStackTraceLogType(LogType.Log, StackTraceLogType.None);
#if XZ_CURRENT
                LuaAppDomain.Initialize(key => key=="bench" ? @"CS={XZControl={ScaleLeft=CSharp['Assembly-CSharp']['XZControl.ScaleLeft']}}
                    return {run=function(code) assert(load(code))() return 0 end}" : null);
                var f=LuaAppDomain.GetFunction<Func<string,int>>("bench","run");
                Measure(code=>f(code));
#else
                using (var env=new LuaEnv()) Measure(code=>env.DoString(code));
#endif
                Debug.Log("XZRESULT|binding-ok");
            }
            catch (Exception e) { Debug.LogError("XZFAIL|" + e); }
#if !UNITY_EDITOR
            Application.Quit();
#endif
        }
    }
}
