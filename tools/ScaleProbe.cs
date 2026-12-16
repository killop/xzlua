using System;
using System.Collections;
using System.Reflection;
using System.Runtime.InteropServices;
using UnityEngine;
using XLua;
using Clock = System.Diagnostics.Stopwatch;

public static class ScaleProbe
{
    // Win64 PROCESS_MEMORY_COUNTERS_EX, same metric as GC60.
    [StructLayout(LayoutKind.Sequential)]
    struct Memory
    {
        public uint size, faults;
        public UIntPtr peak, working, pagedPeak, paged, nonPagedPeak, nonPaged, page, pagePeak, privateUsage;
    }

    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll")] static extern bool K32GetProcessMemoryInfo(IntPtr h, ref Memory m, uint size);

    static long Count(string name)
    {
#if XZLUA_TRACE
        var value = typeof(XZDiagnostics).GetField(name)?.GetValue(null);
        if (value is long n) return n;
#endif
        return -1;
    }

    static int Registered(string name)
    {
#if XZLUA_TRACE
        var table = typeof(SignatureCalls).GetField(name,BindingFlags.NonPublic|BindingFlags.Static);
        if (table?.GetValue(null) is ICollection c) return c.Count;
#endif
        return -1;
    }

    static long start;
    static void Mark(string stage, LuaEnv env, int touched)
    {
        long elapsed = Clock.GetTimestamp()-start;
        if (env != null) { env.FullGc(); env.Tick(); }
        GC.Collect();
        GC.WaitForPendingFinalizers();
        if (env != null) env.Tick();
        long live = GC.GetTotalMemory(true);
        var m = new Memory { size = (uint)Marshal.SizeOf<Memory>() };
        if (!K32GetProcessMemoryInfo(GetCurrentProcess(),ref m,m.size)) throw new Exception("memory");
        Debug.Log($"XZSTAGE|{stage}|{touched}|{elapsed}|{live}|{env?.Memroy ?? 0}|{m.privateUsage.ToUInt64()}|{Count("Prepared")}|{Count("FieldBinds")}|{Count("EventBinds")}|{Count("Typed")}|{Count("Reflected")}");
        start = Clock.GetTimestamp();
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    public static void Run()
    {
        try
        {
            Application.SetStackTraceLogType(LogType.Log, StackTraceLogType.None);
            int n = int.Parse(Environment.GetEnvironmentVariable("XZ_TOUCH"));
            Debug.Log($"XZSCALE|{Application.unityVersion}|{Application.isEditor}|{Clock.Frequency}|{n}");
            start = Clock.GetTimestamp();
            Mark("start",null,0);
            using (var env = new LuaEnv())
            {
                Mark("empty",env,0);
                if (n > 0)
                {
                    env.DoString("a=CS.XZScale.Actor00000()");
                    Mark("type",env,1);
                    env.DoString("assert(a.Value==0)");
                    Mark("one",env,1);
                    // Only inspect legacy tables after arrival at the first field.
                    Debug.Log($"XZTABLES|{Registered("fields")}|{Registered("events")}|{Registered("constructors")}");
                    start = Clock.GetTimestamp();
                    env.DoString("a:Move0(1) assert(a.Value==1)");
                    Mark("method",env,1);
                    env.DoString("for i=1,"+(n-1)+@" do
                        local v=CS.XZScale[string.format('Actor%05d',i)]()
                        v:Move0(1)
                        assert(v.Value==1)
                    end");
                    Mark("spread",env,n);
                    env.DoString(@"function warm()
                        for i=1,10000 do a:Move0(1) end
                        return a.Value
                    end
                    assert(warm()==10001)");
                    Mark("warm",env,n);
                    env.DoString("assert(warm()==20001)");
                    Mark("repeat",env,n);
                }
            }
            Mark("closed",null,0);
            using (var other = new LuaEnv())
            {
                if(n>0) other.DoString("local a=CS.XZScale.Actor00000() a:Move0(1) assert(a.Value==1)");
                Mark("reopen",other,n>0?1:0);
            }
            Debug.Log("XZRESULT|scale-ok");
        }
        catch (Exception e) { Debug.LogError("XZFAIL|" + e); }
#if !UNITY_EDITOR
        Application.Quit();
#endif
    }
}
