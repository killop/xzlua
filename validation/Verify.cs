using System;
using System.Collections.Generic;
using UnityEngine;
using XLua;

namespace XZControl
{
    [GCOptimize, LuaCallCSharp]
    public struct PackedSample
    {
        public int Head;
        public double Middle;
        public float Last;
        public PackedSample(int i, double d, float f) { Head=i+3; Middle=d; Last=f; }
        public static PackedSample operator +(PackedSample a, PackedSample b) =>
            new PackedSample(a.Head-b.Head,a.Middle+b.Middle,a.Last*b.Last);
    }

    [CSharpCallLua]
    public interface IPair { int Eval(int x, int y); }

    public static class ValidationTypes
    {
        [CSharpCallLua]
        public static Type[] Callbacks = {typeof(Func<string,int>),typeof(Func<int,int,int>),typeof(Func<Vector3,Vector3>)};
        [LuaCallCSharp]
        public static Type[] Exports = { typeof(List<int>), typeof(List<Vector3>), typeof(Vector2), typeof(Dictionary<string,int>) };
    }

    [LuaCallCSharp]
    public sealed class Calls : ILuaEventSource
    {
        Action listeners;
        public string Label = "initial";
        public int Length(string value) => value?.Length ?? -1;
        public int Value;
        public int Auto { get; set; }
        public int Changes;
        int number;
        public int Checked { get => number; set { ++Changes; number=value; } }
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
        public int Sum(int a, int b) => Value+a+b;
        public int Plus(Calls other) => Value+other.Value;
        public Vector3 Shift(Vector3 v) => v+new Vector3(Value,0,0);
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
            env.DoString(@"
                proxyReads,proxyWrites=0,0
                proxyTable=setmetatable({},{__index=function(_,k)
                    proxyReads=proxyReads+1
                    if k=='bad' then error('read') end
                    return 13
                end,__newindex=function(t,k,v)
                    proxyWrites=proxyWrites+1
                    rawset(t,k,v*2)
                end})
                pairCount=0
                function checkedPair(x,y)
                    pairCount=pairCount+1
                    if x<0 then error('pair failure') end
                    if x==0 then return '12' end
                    return x+y
                end");
            using (var proxy=env.Global.Get<LuaTable>("proxyTable"))
            {
                Require(proxy.Get<int>("virtual")==13,"metatable read");
                proxy.Set("score",5);
                Require(proxy.Get<int>("score")==10,"metatable write");
                proxy.Set("score",8);
                Require(proxy.Get<int>("score")==8,"raw overwrite");
                proxy.Set("数字",6);
                Require(proxy.Get<int>("数字")==12,"unicode key");
                bool raised=false;
                try { proxy.Get<int>("bad"); }
                catch (Exception) { raised=true; }
                Require(raised,"metatable error");
            }
            using (var function=env.Global.Get<LuaFunction>("checkedPair"))
            {
                Require(function.Func<int,int,int>(4,2)==6,"pair");
                Require(function.Func<int,int,int>(0,2)==12,"pair conversion");
                bool raised=false;
                try { function.Func<int,int,int>(-1,2); }
                catch (LuaException) { raised=true; }
                Require(raised && XLua.LuaDLL.Lua.lua_gettop(env.L)==initial,"pair error");
            }
            env.DoString("assert(pairCount==3 and proxyReads==2 and proxyWrites==2)");
            env.DoString(@"
                opTable={factor=2,Eval=function(self,x,y) return self.factor*x+y end}
                function textLength(v) return #v end
                function vecIdentity(v) return v end");
            var op=env.Global.Get<IPair>("opTable");
            Require(op.Eval(2,5)==9,"interface receiver");
            env.DoString("opTable.Eval=function(s,x,y) return y end");
            Require(op.Eval(2,5)==5,"interface member changed");
            env.DoString("opTable.Eval=nil; setmetatable(opTable,{__index={Eval=function(s,x,y) return x end}})");
            Require(op.Eval(2,5)==2,"inherited function");
            var textLength=env.Global.Get<Func<string,int>>("textLength");
            Require(textLength("test")==4 && textLength("中文")==6 && textLength("xyz")==3,"text argument");
            var identity=env.Global.Get<Func<Vector3,Vector3>>("vecIdentity");
            Require(identity(Vector3.one)==Vector3.one && identity(Vector3.up)==Vector3.up,"vector argument");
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

        static void VerifyLayout(LuaEnv env)
        {
            var obj = new Calls { Value = 5, Auto = 2 };
            var list = new List<int> { 5, 7 };
            var array = new int[] { 9, 10 };
            var points = new List<Vector3> { new Vector3(1,2,3), new Vector3(2,4,6) };
            env.Global.Set("subject",obj);
            env.Global.Set("values",list);
            env.Global.Set("items",array);
            env.Global.Set("points",points);
            var iterator = list.GetEnumerator();
            Require(iterator.MoveNext(), "list initial state");
            env.DoString(@"
                local a,b,c=subject,values,items
                local V=CS.UnityEngine.Vector3
                local vec = V(1,2,3)
                for i=1,500 do
                    assert(a:Sum(4,2)==11 and a:Plus(a)==10)
                    local shifted=a:Shift(vec)
                    assert(shifted.x==6 and shifted.y==2 and shifted.z==3)
                end
                local function label() return a.Label end
                for i=1,300 do assert(label()=='initial') end
                a.Label='中文'
                collectgarbage()
                assert(label()=='中文')
                a.Label=nil
                assert(label()==nil)
                a.Label='new'
                assert(label()=='new')
                local function length(s) return a:Length(s) end
                for i=1,100 do assert(length('xyz')==3 and length('abcde')==5) end
                assert(length('中文')==2 and length(nil)==-1 and length(string.rep('x',80))==80)
                local dispatch={op=CS.XZControl.Calls.Sub}
                local function repeated()
                    local s=0
                    for i=1,5000 do s=s+dispatch.op(i,1) end
                    return s
                end
                assert(repeated()==12497500)
                dispatch.op=function(x,y) return y end
                assert(repeated()==5000)
                local function update(p)
                    for i=1,5000 do
                        p[0]=p[0]+vec
                    end
                end
                update(points)
                assert(points[0].x==5001 and points[0].y==10002 and points[0].z==15003)
                local sum=0
                for i=1,5000 do
                    local v=V(1,2,i)
                    sum=sum+v.z
                end
                assert(sum==12502500)
                local t=V(1,2,3)
                t.x=21
                assert(t.x==21 and t.y==2 and t.z==3)
                local v2=CS.UnityEngine.Vector2(4,5)
                v2=v2+v2
                assert(v2.x==8 and v2.y==10)
                function indexed(l,i) return l[i] end
                function write(l,i,v) l[i]=v end
                for i=1,5000 do
                    a.Value=a.Value+1
                    a.Auto=a.Auto+2
                    b[0]=b[0]+1
                    c[0]=c[0]+2
                end
                assert(a.Value==5005 and a.Auto==10002 and b[0]==5005 and c[0]==10009)
                for i=1,40 do
                    assert(indexed(b,1)==7 and indexed(c,1)==10)
                    write(b,1,7)
                end
                assert(not pcall(indexed,b,-1) and not pcall(write,b,2,0))
                assert(not pcall(indexed,c,2) and not pcall(write,c,-1,0))
                assert(not pcall(write,b,1,'bad'))
                for i=1,40 do a.Checked=i end
                assert(a.Changes==40 and a.Checked==40)
                function field(o) return o.Value end
                for i=1,40 do assert(field(a)==5005) end
                local co=coroutine.create(function() return field(a) end)
                local ok,v=coroutine.resume(co)
                assert(ok and v==5005)
            ");
            Require(obj.Value==5005 && obj.Auto==10002 && obj.Changes==40 &&
                    list[0]==5005 && array[0]==10009 && points[0].z==15003, "layout writeback");
            bool invalidated=false;
            try { iterator.MoveNext(); }
            catch (InvalidOperationException) { invalidated=true; }
            Require(invalidated,"list version");
            list.Clear();
            env.DoString("assert(not pcall(indexed,values,0))");
            list.Capacity=64;
            list.Add(84);
            env.DoString("assert(indexed(values,0)==84)");
#if XZLUA_VM && !XZLUA_BOXED_VECTORS
            env.DoString("local a=CS.UnityEngine.Vector3(1,2,3); local b=a; b.x=9; assert(a.x==1 and b.x==9)");
#endif
            env.DoString(@"
                local P=CS.XZControl.PackedSample
                local p,q=P(2,2.25,4),P(1,4.5,3)
                local result=p+q
                assert(result.Head==4 and result.Middle==6.75 and result.Last==12)
                local alias=result
                alias.Last=17
                assert(result.Last==17)
                collectgarbage()
                local n=0
                local mt=getmetatable(p)
                local release=mt.__gc
                mt.__gc=function(x) n=n+1; release(x) end
                do local x=P(7,8,9); assert(x.Head==10) end
                collectgarbage()
                mt.__gc=release
                assert(n>0)
            ");
            var returned = env.DoString("return points[0]")[0];
            Require(returned is Vector3 v && v.y==10002,"vector return");
            env.DoString(@"
                local dead=other
                for i=1,40 do assert(field(dead)==0) end
                xlua.release(dead)
                local ok,v=pcall(field,dead)
                assert(not ok or v==nil)
                local mt=getmetatable(subject)
                local old=mt.__index
                mt.__index=function(o,k) if k=='Value' then return 73 end return old(o,k) end
                assert(field(subject)==73)
                mt.__index=old
                assert(field(subject)==5005)
                local _,getters=debug.getupvalue(old,2)
                local prev=getters.Value
                getters.Value=function() return -9 end
                assert(field(subject)==-9)
                getters.Value=prev
                assert(field(subject)==5005)
            ");
        }

        public static void Run()
        {
            Calls.Count=Calls.FailAt=0;
            long direct=XZDiagnostics.Typed, reflection=XZDiagnostics.Reflected, machine=Counter();
            try
            {
                var env = new LuaEnv();
                RunCalls(env);
                VerifyLayout(env);
                ulong fields=0, indices=0, vectors=0, constructors=0, methods=0, packedReads=0, packedCollections=0;
#if XZLUA_VM
                fields=XZDiagnostics.xzlua_layout_count(env.L,0);
                indices=XZDiagnostics.xzlua_layout_count(env.L,1);
                vectors=XZDiagnostics.xzlua_layout_count(env.L,2);
                constructors=XZDiagnostics.xzlua_layout_count(env.L,3);
                methods=XZDiagnostics.xzlua_layout_count(env.L,4);
                packedReads=XZDiagnostics.xzlua_layout_count(env.L,5);
                packedCollections=XZDiagnostics.xzlua_layout_count(env.L,6);
                Require(packedReads>0 && packedCollections>0,"missing packed paths");
#endif
                Debug.Log($"XZLAYOUT|{fields}|{indices}|{vectors}|{constructors}|{methods}|{packedReads}|{packedCollections}");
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
