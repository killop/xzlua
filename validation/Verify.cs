using System;
using System.Collections.Generic;
using UnityEngine;
using XLua;

namespace XZControl
{
    public static class ValidationTypes
    {
        [LuaCallCSharp]
        public static Type[] Exports = { typeof(List<int>), typeof(Dictionary<string,int>) };
    }

    [LuaCallCSharp]
    public sealed class Calls : ILuaEventSource
    {
        Action listeners;
        public int Removes;
        public event Action Updated
        {
            add { listeners += value; }
            remove { ++Removes; listeners -= value; }
        }
        public bool TryGetEventListeners(string name, out Delegate result)
        {
            result = listeners;
            return name == nameof(Updated);
        }
        public void Fire() => listeners?.Invoke();
        public static int Count, FailAt;
        public static int Add(int a, int b)
        {
            if (++Count == FailAt) throw new InvalidOperationException("after-entry");
            return a + b;
        }

        public static int Sub(int a, int b) => a - b;
        public int Shape(int a) => 10;
        public int Shape(int a, int b) => 20;
        public int Shape(int a, double b) => 30;
        public int Choose(int n) => 1;
        public int Choose(double n) => 2;
        public int Choose(Calls obj) => 3;
        public int Choose(string text) => 4;
        public int Choose(LuaTable t) { t.Dispose(); return 5; }
        public int Default(int a=7) => a;
        public int Output(int x, out int y) { y = 2*x; return x+1; }
        public int Update(int x, ref int y) { y += x; return x+1; }
        public int Optional(string value) => value == null ? 1 : 2;
        public int Table(LuaTable value) { using (value) return value.Get<int>("key"); }
        public int Rest(params int[] a) => a.Length;
        public int Reenter(Func<int,int> action, ref int x)
        {
            int save = x;
            x += action(x);
            return save;
        }
    }

    public static class Verify
    {
        static long Counter()
        {
#if XZLUA_VM
            return (long)XZDiagnostics.xzlua_compiled_calls();
#else
            return 0;
#endif
        }

        static void Require(bool ok, string reason)
        {
            if (!ok) throw new InvalidOperationException(reason);
        }

        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
        static void RunCalls(LuaEnv env)
        {
            int initial = XLua.LuaDLL.Lua.lua_gettop(env.L);
            using (var table = env.NewTable())
            {
                table.Set("score", 9);
                table.SetInPath("score", 13);
                Require(table.ContainsKey("score") && table.Get<int>("score") == 13 &&
                        table.GetInPath<int>("score") == 13, "table codecs");
                for (int i = 0; i < 2; ++i)
                {
                    try
                    {
                        if (i == 0) table.Get<int>("missing");
                        else table.GetInPath<int>("missing");
                        throw new Exception("nil accepted");
                    }
                    catch (InvalidCastException) { }
                    Require(XLua.LuaDLL.Lua.lua_gettop(env.L) == initial, "table frame leaked");
                }
                table.Set("decimal", 2.5m);
                Require(table.Get<decimal>("decimal") == 2.5m, "translator-specific codec");
            }
            var instance = new Calls();
            env.Global.Set("instance", instance);
            env.Global.Set("list", new List<int> { 13, 17 });
            env.Global.Set("dict", new Dictionary<string,int> { {"key", 9} });
            int hosts=0;
            var other=new Calls();
            env.Global.Set("other", other);
            instance.Updated += () => ++hosts;
            env.DoString("function a() error('orphan') end; function b() error('orphan') end; " +
                         "instance:Updated('+',a); other:Updated('+',a)");
            other.Updated += () => ++hosts;
            env.DoString("instance:Updated('+',b); other:Updated('+',b)");
            env.Global.Set("pair",env.Global.Get<Action>("a")+env.Global.Get<Action>("b"));
            env.DoString("instance:Updated('-',pair); other:Updated('-',pair); pair=nil");
            env.DetachEvents();
            instance.Fire();
            other.Fire();
            Require(instance.Removes==1 && other.Removes==3 && hosts==2, "event ownership");
            var r = env.DoString(@"
                assert(instance:Shape(3)==10 and instance:Shape(3,4)==20 and instance:Shape(3,4.5)==30)
                assert(not pcall(function() instance:Shape({}) end))
                assert(not pcall(function() instance:Shape(1,2,3) end))
                assert(list[0]==13 and list[1]==17)
                list[0]=41
                assert(list[0]==41 and list[1]==17 and dict:get_Item('key')==9)
                assert(not pcall(function() return list[9] end))
                local ok,x=dict:TryGetValue('key')
                assert(ok and x==9)
                local y,z=instance:Output(6)
                assert(y==7 and z==12)
                y,z=instance:Update(6,9)
                assert(y==7 and z==15)
                assert(instance:Optional(nil)==1 and instance:Table({key=42})==42)
                local function choose(x) return instance:Choose(x) end
                for i=1,50 do
                    assert(choose(3)==1 and choose(2.5)==2 and choose(2147483648)==2)
                    assert(choose(instance)==3 and choose('x')==4)
                    assert(instance:Default()==7 and instance:Rest(1,2,3)==3)
                end
                assert(not pcall(function() instance:Rest(1,2,'bad') end))
                local function inner(x)
                    local a,b=instance:Reenter(function(y) return y*2 end,4)
                    assert(a==4 and b==12)
                    return x+1
                end
                local a,b=instance:Reenter(inner,5)
                assert(a==5 and b==11)
                local calls=CS.XZControl.Calls
                local add,sub=calls.Add,calls.Sub
                function loop(f,n)
                    local s=0
                    for i=1,n do s=s+f(i,3) end
                    return s
                end
                function pure(n)
                    local s=0
                    for i=1,n do s=s+i end
                    return s
                end
                assert(pure(10000)==50005000)
                assert(loop(add,10000)==50035000)
                assert(loop(sub,10000)==49975000)
                return true");
            Require((bool)r[0] && Calls.Count==10000, "business calls");
            Calls.FailAt=Calls.Count+8192;
            var failed=env.DoString(@"
                local ok,err=pcall(loop,CS.XZControl.Calls.Add,10000)
                return not ok and tostring(err):find('after-entry',1,true)~=nil");
            Require((bool)failed[0] && Calls.Count==Calls.FailAt,"exception replay");
            Require(Convert.ToInt32(env.DoString("return loop(CS.XZControl.Calls.Sub,10)")[0])==25,
                    "post-failure call");
        }

        public static void Run()
        {
            Calls.Count=Calls.FailAt=0;
            long direct=XZDiagnostics.Typed, reflection=XZDiagnostics.Reflected, machine=Counter();
            try
            {
                var env = new LuaEnv();
                RunCalls(env);
                env.FullGc();
                GC.Collect();
                GC.WaitForPendingFinalizers();
                env.Tick();
                env.Dispose();
                long calls=Counter()-machine;
                Require(XZDiagnostics.Typed>direct && XZDiagnostics.Reflected>reflection, "execution paths");
                int jit=0;
                ulong ic=0, entries=0;
#if XZLUA_VM
                jit=XZDiagnostics.xzlua_jit_enabled();
                ic=XZDiagnostics.xzlua_cached_calls();
                entries=XZDiagnostics.xzlua_jit_entries();
                Require(ic>0 && (jit==1 ? entries>0 && calls>0 : entries==0 && calls==0), $"VM entry evidence {jit} {ic} {entries} {calls}");
#endif
                Debug.Log($"XZPLAN|{XZDiagnostics.Typed-direct}|{XZDiagnostics.Reflected-reflection}|{Calls.Count}|{jit}|{ic}|{entries}|{calls}");
            }
            catch (Exception e)
            {
                Debug.LogError("XZFAIL|"+e);
                if (!Application.isEditor) Application.Quit(1);
                throw;
            }
        }

#if !UNITY_EDITOR
        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        static void Before() => Run();
#endif

#if UNITY_EDITOR
        public static void Editor()
        {
            Run();
            var probe = typeof(Verify).Assembly.GetType("ControlProbe");
            probe.GetMethod("Run").Invoke(null, null);
        }
#endif
    }
}
