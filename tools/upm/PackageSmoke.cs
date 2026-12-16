using System;
using System.Runtime.CompilerServices;
using UnityEngine;
using XLua;

public static class PackageSmoke
{
    [MethodImpl(MethodImplOptions.NoInlining)]
    static void Exercise(LuaEnv env)
    {
        env.DoString(@"
            local a=CS.Example.Actor()
            a.Count=40
            a.Property=3
            assert(a.Count+a.Property==43)
            assert(a:Choose(1)=='int' and a:Choose('test')=='string')
            assert(a:Apply(function(v) return v+1 end)==41)
            assert(a:Read({Value=42})==42)
            local r,n,m=a:Ref(1)
            assert(r==7 and n==41 and m==2)
            local count=0
            local function hit() count=count+1 end
            a:Changed('+',hit)
            a:Move(CS.Example.Point(4,5,6))
            assert(a.Position.X==4 and count==1)
            a:Changed('-',hit)
            a:Move(CS.Example.Point(7,8,9))
            assert(a.Position.Z==9 and count==1)
            assert(a:Details().Value==22)
            local array=CS.System.Array.CreateInstance(typeof(CS.Example.Point),1)
            array[0]=a.Position
            assert(array[0].Y==8)
        ","game");
        var pass=env.LoadString<Example.Transform>("local v=...; return v");
        var point=pass(new Example.Point(21,22,23));
        if (point.X!=21 || point.Y!=22 || point.Z!=23)
            throw new Exception("generated struct delegate did not round-trip");
        using (LuaTable table = env.NewTable())
        {
            table.Set("score",71);
            if (table.Get<int>("score") != 71) throw new Exception("table");
        }
        using (var function = env.LoadString("return 17"))
            if (Convert.ToInt32(function.Call()[0]) != 17) throw new Exception("function");
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    public static void Run()
    {
        try
        {
            Application.SetStackTraceLogType(LogType.Log, StackTraceLogType.None);
            string module = SignatureCalls.ActiveId;
            if (typeof(LuaEnv).Assembly.GetName().Name != "XZLua.Runtime" || !DelegateBridge.Gen_Flag ||
                string.IsNullOrEmpty(module)) throw new Exception("no project registration");
            var bindings = Array.Find(AppDomain.CurrentDomain.GetAssemblies(),
                a => !a.IsDynamic && a.GetType("XLua.XZLuaModule",false) != null);
            if (bindings == null || bindings == typeof(LuaEnv).Assembly)
                throw new Exception("wrong module owner");
            for (int i=0; i<2; ++i)
            {
                using (var env = new LuaEnv())
                {
                    Exercise(env);
                    env.FullGc();
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    env.Tick();
                }
            }
            Debug.Log("XZMODULE|" + bindings.GetName().Name + "|" +
                      typeof(Example.Actor).Assembly.GetName().Name + "|" + module);
            Debug.Log("XZRESULT|upm-ok");
        }
        catch (Exception ex) { Debug.LogError("XZFAIL|" + ex); }
#if !UNITY_EDITOR
        Application.Quit();
#endif
    }
}
