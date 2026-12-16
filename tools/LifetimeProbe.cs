using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using UnityEngine;
using Unity.Profiling;
using XLua;
using Clock = System.Diagnostics.Stopwatch;

namespace Lifetime
{
    [LuaCallCSharp, GCOptimize]
    public struct Position
    {
        public int X,Y,Z;
        public Position(int x,int y,int z) { X=x; Y=y; Z=z; }
    }

    [LuaCallCSharp]
    public sealed class Counter
    {
        public int Value;
        public event Action Changed;
        public bool Attached() => Changed != null;
        public void Raise() => Changed?.Invoke();
        public int Bump(int n) => Value+n;
        public int Small(int a) => a;
        public int Small(int a, int b) => a+b;
        // OVERLOADS
    }

    public static class Probe
    {
        [CSharpCallLua] public static Type[] Delegates => new[] { typeof(Action) };

        [StructLayout(LayoutKind.Sequential)]
        struct Memory
        {
            public uint size, faults;
            public UIntPtr peak, working, pagedPeak, paged, nonPagedPeak, nonPaged, page, pagePeak, privateUsage;
        }
        [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
        [DllImport("kernel32.dll")] static extern bool K32GetProcessMemoryInfo(IntPtr h, ref Memory m, uint size);

#if !UNITY_EDITOR
        [DllImport("__Internal", CallingConvention=CallingConvention.Cdecl)]
        static extern void GC_get_heap_usage_safe(IntPtr heap, IntPtr free, IntPtr unmapped,
                                                   IntPtr since, out ulong total);
#endif
#if XZLUA_VM && !XZ_LEGACY_PROBE
        [DllImport("xlua", CallingConvention=CallingConvention.Cdecl)]
        static extern ulong xzlua_storage(IntPtr state,int metric);
        static long Storage(int metric, IntPtr state=default) => checked((long)xzlua_storage(state,metric));
#else
        static long Storage(int metric, IntPtr state=default) => -1;
#endif
        static long Allocated()
        {
#if UNITY_EDITOR
            return -1;
#else
            GC_get_heap_usage_safe(IntPtr.Zero,IntPtr.Zero,IntPtr.Zero,IntPtr.Zero,out ulong total);
            return checked((long)total);
#endif
        }

        static long Delta(long before) => before < 0 ? -1 : Allocated()-before;
        static ProfilerRecorder Events() =>
            ProfilerRecorder.StartNew(ProfilerCategory.Memory,"GC.Alloc",16384,
                                      ProfilerRecorderOptions.CollectOnlyOnCurrentThread);
        static int Hits(ProfilerRecorder r) => r.Valid ? r.Count : -1;

        static object Field(object target, string name) =>
            target.GetType().GetField(name,BindingFlags.Instance|BindingFlags.NonPublic|BindingFlags.Public).GetValue(target);
        static long Count(string name) => (long)(typeof(XZDiagnostics).GetField(name)?.GetValue(null) ?? -1L);
        static void Check(bool value,string why)
        {
            if (!value) throw new Exception(why);
        }

        sealed class Sample
        {
            internal readonly List<WeakReference> Owners = new List<WeakReference>();
            internal readonly List<WeakReference> Bindings = new List<WeakReference>();
            internal int Wrappers;
            internal void Track(LuaEnv env, Counter value)
            {
                var translator = Field(env,"translator");
                Owners.Add(new WeakReference(env));
                Owners.Add(new WeakReference(translator));
                Owners.Add(new WeakReference(value));
                foreach (object entry in (IEnumerable)Field(translator,"fix_cs_functions"))
                {
                    // Observe old delegate tables and new slots without forcing cold bindings.
                    var payload = entry is Delegate ? entry : Field(entry,"Value");
                    if (!(payload is Delegate d)) continue;
                    ++Wrappers;
                    if (d.Target is MethodWrap wrap) Bindings.Add(new WeakReference(wrap));
                }
                Check(Bindings.Count > 0,"no method plans observed");
            }
        }

        static int Pending(LuaEnv env) => ((ICollection)Field(env,"refQueue")).Count;

        [MethodImpl(MethodImplOptions.NoInlining)]
        static Counter Open(LuaEnv env,int value)
        {
            env.DoString("assert(CS.Lifetime.Position(1,2,3).X==1); a=CS.Lifetime.Counter(); a.Value="+value+
                "; hits=0; a:Changed('+',function() hits=hits+1 end)");
            var counter = env.Global.Get<Counter>("a");
            Check(counter.Attached() && counter.Value==value,"open");
            return counter;
        }

        static void Hit(LuaEnv env,Counter c,int expected)
        {
            c.Raise();
            Check(env.Global.Get<int>("hits")==expected,"wrong callback");
            env.DoString("assert(a:Bump(1)=="+(c.Value+1)+")");
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void Pair(Sample sample)
        {
            var a=new LuaEnv();
            var b=new LuaEnv();
            var x=Open(a,10);
            var y=Open(b,20);
            Hit(a,x,1); Hit(b,y,1); Hit(a,x,2);
            sample.Track(a,x);
            Shutdown(a);
            Check(!x.Attached() && y.Attached() && Pending(a)==0,"unbalanced A");
            Hit(b,y,2);
            sample.Track(b,y);
            Shutdown(b);
            Check(!y.Attached() && Pending(b)==0,"unbalanced B");
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void Measure(LuaEnv env,string label,string script)
        {
            var call=env.LoadString<Action>("for i=1,30000 do "+script+" end");
            call();
            call();
            for (int i=0;i<5;i++)
            {
                using var events=Events();
                long alloc = Allocated();
                long start = Clock.GetTimestamp();
                call();
                long elapsed = Clock.GetTimestamp()-start;
                long bytes = Delta(alloc);
                Debug.Log($"XZCOST|{label}|{elapsed}|{bytes}|{Hits(events)}");
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void Timings(LuaEnv env)
        {
            Measure(env,"single","a:Bump(2)");
            Measure(env,"small","a:Small(2,5)");
            Measure(env,"large","a:Many(2,5)");
            Measure(env,"late","a:Many(2,5,4,3,6,7,8,1)");
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static LuaEnv Cycle(Sample sample, int round, int first)
        {
            long before = Allocated();
            long start=Clock.GetTimestamp();
            var env=new LuaEnv();
            long init=Clock.GetTimestamp()-start;
            var c=Open(env,round);
            env.Global.Set("member",typeof(Counter).GetMethod("Bump"));
            long candidates=XZDiagnostics.Candidates;
            long aliases=Count("AliasHits");
            long analyses=Count("Analyses");
            long hits=Count("MetadataHits");
            using var events=Events();
            long bytes=Allocated();
            start=Clock.GetTimestamp();
            env.DoString(@"assert(a:Bump(5)==a.Value+5)
                local previous
                for i=1,8 do
                    local f=xlua.tofunction(member)
                    assert(f~=previous and f(a,4)==a.Value+4)
                    previous=f
                end");
            long cold=Clock.GetTimestamp()-start;
            long allocated=Delta(bytes);
            int allocations=Hits(events);
            events.Stop();
            long total=XZDiagnostics.Candidates-candidates;
            long saved=aliases<0?-1:Count("AliasHits")-aliases;
            Check(saved<0 ? total==9 : total==2 && saved==7,"alias counts "+total+" "+saved);
            long old=analyses<0?total:Count("Analyses")-analyses;
            long reused=hits<0?-1:Count("MetadataHits")-hits;
            Debug.Log($"XZALIAS|{round}|{total}|{old}|{reused}|{cold}|{allocated}|{allocations}|{saved}");
            env.DoString("for i="+first+","+(first+7)+@" do
                local x=CS.Lifetime['T'..i](); assert(x:Identify()==i)
            end");
            Hit(env,c,1);
            env.FullGc();
            env.Tick();
            sample.Track(env,c);
            long live=GC.GetTotalMemory(true);
            if (round==1)
            {
                Timings(env);
                Debug.Log($"XZINDEX|{Count("ArityGroups")}|{Count("ArityBytes")}|{Count("ArityLookups")}");
            }
            var state=(IntPtr)Field(env,"rawL");
            Debug.Log($"XZSTORE|{round}|{Storage(0)}|{Storage(1)}|{Storage(2)}|{Storage(3,state)}|{Storage(4,state)}");
            long created=Delta(before);
            int stack=XLua.LuaDLL.Lua.lua_gettop((IntPtr)Field(env,"rawL"));
            Check(stack==0,"stack");
            Debug.Log($"XZOPEN|{round}|{init}|{created}|{live}|{env.Memroy}|{Pending(env)}|{sample.Wrappers}|{sample.Bindings.Count}|{XZDiagnostics.Candidates}|{XZDiagnostics.Prepared}|{XZDiagnostics.FieldBinds}|{XZDiagnostics.EventBinds}|{XZDiagnostics.ConstructorBinds}");
            env.DetachEvents();
            Check(!c.Attached(),"subscriber still present");
            return env;
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void Shutdown(LuaEnv env)
        {
            env.DetachEvents();
            // The publisher remains externally reachable. A detached listener
            // must no longer run, even before either collector has run.
            env.DoString(@"local old=hits; a:Raise(); assert(hits==old)
                a=nil; member=nil; collectgarbage('collect')");
            env.FullGc();
            GC.Collect();
            GC.WaitForPendingFinalizers();
            env.Tick();
            env.Dispose();
            Check(Pending(env)==0,"pending queue");
            Debug.Log($"XZRELEASE|{Storage(1)}|{Pending(env)}");
        }

        static void Close(Sample s,int round)
        {
            GC.Collect();
            GC.WaitForPendingFinalizers();
            long live=GC.GetTotalMemory(true);
            var m=new Memory { size=(uint)Marshal.SizeOf<Memory>() };
            Check(K32GetProcessMemoryInfo(GetCurrentProcess(),ref m,m.size),"private bytes");
            int owners=s.Owners.FindAll(r => r.IsAlive).Count;
            int plans=s.Bindings.FindAll(r => r.IsAlive).Count;
            Debug.Log($"XZCLOSE|{round}|{live}|{m.privateUsage.ToUInt64()}|{s.Owners.Count}|{owners}|{s.Bindings.Count}|{plans}|{Count("Analyses")}|{Count("MetadataHits")}|{Count("MetadataEntries")}");
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        public static void Run()
        {
            try
            {
                Application.SetStackTraceLogType(LogType.Log,StackTraceLogType.None);
                bool grow=Environment.GetEnvironmentVariable("XZ_CASE")=="grow";
                Debug.Log($"XZLIFE|{Application.unityVersion}|{Application.isEditor}|{Clock.Frequency}|{grow}");
                var sample=new Sample();
                var owners=new List<WeakReference>();
                var bindings=new List<WeakReference>();
                Pair(sample);
                owners.AddRange(sample.Owners);
                bindings.AddRange(sample.Bindings);
                Close(sample,-1);
                for (int i=0;i<16;i++)
                {
                    sample=new Sample();
                    Shutdown(Cycle(sample,i,grow?8*i:0));
                    Close(sample,i);
                    owners.AddRange(sample.Owners);
                    bindings.AddRange(sample.Bindings);
                }
                GC.Collect();
                GC.WaitForPendingFinalizers();
                GC.Collect();
                Debug.Log($"XZWEAK|{owners.Count}|{owners.FindAll(r=>r.IsAlive).Count}|{bindings.Count}|{bindings.FindAll(r=>r.IsAlive).Count}");
                Debug.Log("XZRESULT|life-ok");
            }
            catch (Exception error) { Debug.LogError("XZFAIL|"+error); }
#if !UNITY_EDITOR
            Application.Quit();
#endif
        }
    }
}
