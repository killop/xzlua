using System;
using System.Runtime.CompilerServices;
using UnityEngine;
using XLua;

namespace XZControl
{
    [LuaCallCSharp]
    public class ScaleBase
    {
        public virtual int Kind() => 1;
    }

    [LuaCallCSharp]
    public sealed partial class ScaleLeft : ScaleBase
    {
        public int RouteAttempts;
        internal int Calls;
        internal float LastFloat;
        internal double LastDouble;
        public void PutFloat(float value)
        {
            ++Calls;
            if (value == -99) throw new InvalidOperationException("single failed");
            LastFloat = value;
        }
        public void PutDouble(double value) { ++Calls; LastDouble = value; }
        public void Advance() { ++Calls; }
        public void PutInt(int value) { ++Calls; Value = value; }
        internal int[] HeldTail;
        public int RouteSum(int n, int bias = -31)
        {
            ++RouteAttempts;
            if (n == -99) throw new ArgumentException("once");
            return n + bias;
        }
        public int RouteSum(int a, int b, int c) => a + b * 2 + c * 3;
        public int RouteSum(string label, int start, params int[] tail)
        {
            ++RouteAttempts;
            if (start == -99) throw new ArgumentException("once");
            HeldTail = tail;
            int sum = label.Length + start;
            foreach (var n in tail) sum += n;
            return sum;
        }
        public int Value;
        public int AutoValue { get; set; }
        public event Action Changed;
        public override int Kind() => 2;
        public void Move(float value) => Value += (int)value;
        public int Attack(ScaleLeft other) => other.Value+100;
        public int Attack(ScaleRight other) => other.Value+200;
        public void Raise() => Changed?.Invoke();
        public int Runs;
        public int Choose(int x) { ++Runs; if (x==-1) throw new Exception("one attempt"); return 1; }
        public int Choose(double x) => 2;
        public int Choose(int x, int y) => 3;
        public int Choose(int x, int y, int z) => 4;
        public int Choose(int a,int b,int c,int d) => 5;
        public int Choose(int a,int b,int c,int d,int e) => 6;
        public int Choose(int a,int b,int c,int d,int e,int f) => 7;
        public int Choose(int a,int b,int c,int d,int e,int f,int g) => 8;
        public int Choose(out int result) { result=91; return 9; }

        public static int Fold(ref int value) { value+=1; return 1; }
        public static int Fold(int a,int b) => 2;
        public static int Fold(int a,int b,int c) => 3;
        public static int Fold(int a,int b,int c,int d) => 4;
        public static int Fold(int a,int b,int c,int d,int e) => 5;
        public static int Fold(int a,int b,int c,int d,int e,int f) => 6;
        public static int Fold(int a,int b,int c,int d,int e,int f,int g) => 7;
        public static int Fold(int a,int b,int c,int d,int e,int f,int g,int h) => 8;
        internal Action Nested;
        // The second argument exercises the shared reader even after warm-up.
        // Its int counterpart can also be published as a native SameReceiver.
        public int FastRead(ScaleLeft arg) => Read(arg,0);
        public int Read(ScaleLeft arg, int offset)
        {
            Nested?.Invoke();
            if (arg == null) return -1;
            if (arg.Value == -1) throw new ArgumentException("rejected");
            return arg.Value+offset;
        }
        public static int Four(ScaleLeft a, ScaleRight b, ScaleLeft c, ScaleRight d)
            => a.Value + 10*b.Value + 100*c.Value + 1000*d.Value;
        public int Branch(ScaleLeft a, ScaleRight b) => a.Value+b.Value;
        public int Branch(object a, ScaleLeft b) => a == this ? b.Value : -2;
        public int Pair(ScaleLeft a, out int x) { x = a.Value; return 1; }
        public void Set(ScaleLeft a) { Runs = a.Value; }
        public void Unused() => throw new NotSupportedException();
    }

    [LuaCallCSharp]
    public sealed class ScaleRight
    {
        public int Value;
        public void Move(float value) => Value -= (int)value;
    }

    [LuaCallCSharp]
    public sealed class CatalogTarget
    {
        public int Value;
        public event Action Changed;
        public void Fire() => Changed?.Invoke();
        public void Add(float x) => Value += (int)x;
        public void Increment() => ++Value;
        public void Set(int x) => Value=x;
        public void Throw(double x) { ++Value; throw new InvalidOperationException("catalog failed"); }
        public void ByRef(ref int x) { x += Value; }
        public void Optional(int x = 4) => Value=x;
        public int Get() => Value;
        public void Clear() => Value=0;
    }

    [LuaCallCSharp]
    public sealed class CatalogFailure
    {
        internal static int Attempts;
        public CatalogFailure() { ++Attempts; throw new InvalidOperationException("ctor failed"); }
    }

    public static class BindingChecks
    {
        // Read stack depth outside timed code without exposing the state in the public API.
        internal static IntPtr State(LuaEnv env) =>
            (IntPtr)typeof(LuaEnv).GetField("rawL", System.Reflection.BindingFlags.Instance |
                System.Reflection.BindingFlags.NonPublic).GetValue(env);

        static void Check(bool value, string operation)
        {
            if (!value) throw new InvalidOperationException("binding check failed: " + operation);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void Exercise(LuaEnv env, ScaleLeft left)
        {
            var before = XZDiagnostics.Candidates;
            var fields = XZDiagnostics.FieldBinds;
            var events = XZDiagnostics.EventBinds;
            env.Global.Set("baseInstance",new ScaleBase());
            env.Global.Set("left",left);
            env.Global.Set("right",new ScaleRight());
            env.DoString("move=left.Move attack=left.Attack assert(type(left.Unused)=='function')");
            Check(XZDiagnostics.Candidates==before && XZDiagnostics.FieldBinds==fields &&
                  XZDiagnostics.EventBinds==events,"lookup bound unused members");
#if XZLUA_STANDARD_HOST && !UNITY_EDITOR
            ulong nativeReads = XZDiagnostics.xzlua_layout_count(State(env),0);
#endif
            env.DoString("assert(left.Value==0 and left.Value==0)");
#if XZLUA_STANDARD_HOST && !UNITY_EDITOR
            Check(XZDiagnostics.FieldBinds==fields && XZDiagnostics.xzlua_layout_count(State(env),0)==nativeReads+2,
                  "native field reads");
#else
            Check(XZDiagnostics.FieldBinds==fields+1,"first read");
#endif
            env.DoString("move(left,4) move(left,1) right:Move(3)");
#if (XZLUA_STANDARD_HOST || XZLUA_VM) && ENABLE_IL2CPP && UNITY_STANDALONE_WIN && UNITY_2022_3 && !UNITY_EDITOR && !HOTFIX_ENABLE && !XZLUA_REFLECTION_CATALOG && !XZLUA_LEGACY_SLOTS
            // ScaleRight.Move has a single public declaration. It must install
            // a native plan without allocating a managed candidate.
            const int managedPlans=1;
            var prior=XZDiagnostics.xzlua_layout_count(State(env),8);
            env.DoString("right:Move(0) assert(right.Value==-3)");
            Check(XZDiagnostics.xzlua_layout_count(State(env),8)==prior+1,"catalog method was not cached");
#else
            const int managedPlans=2;
#endif
            Check(XZDiagnostics.Candidates==before+managedPlans,"typed receiver plans");
            env.DoString(@"
                assert(not pcall(move,right,2))
                assert(not pcall(move,nil,2))
                assert(left.Value==5 and right.Value==-3)
                for i=1,128 do
                    assert(attack(left,left)==105 and attack(left,right)==197)
                end
                assert(not pcall(attack,left,42))
                assert(attack(left,right)==197)
            ");
            Check(XZDiagnostics.Candidates==before+managedPlans+2,"overload snapshot");
            env.DoString(@"
                assert(left:Kind()==2)
                local base=baseInstance.Kind
                assert(base(left)==2)
                calls=0
                function handler() calls=calls+1 end
                left:Changed('+',handler)
                left:Raise()
                assert(calls==1)
            ");
            Check(XZDiagnostics.EventBinds==events+1,"unexpected detach preparation");
            env.DoString("left:Changed('-',handler) left:Raise() assert(calls==1)");
            Check(XZDiagnostics.EventBinds==events+2,"detach was not bound");
            long groups = XZDiagnostics.ArityGroups;
            int stack = XLua.LuaDLL.Lua.lua_gettop(State(env));
            env.DoString(@"
                for i=1,128 do assert(left:Choose(i)==1) end
                assert(left:Choose(2.75)==2 and left:Choose(2147483648)==2)
                assert(left:Choose(1,2)==3 and left:Choose(1,2,3,4,5,6,7)==8)
                local n,output=left:Choose()
                assert(n==9 and output==91)
                n,output=left:Choose(nil)
                assert(n==9 and output==91)
                assert(not pcall(left.Choose,right,1,2))
                assert(not pcall(left.Choose,left,1,nil))
                assert(not pcall(left.Choose,left,1,2,3,4,5,6,7,8))
                assert(not pcall(left.Choose,left,-1) and left.Runs==129)
                local T=CS.XZControl.ScaleLeft
                local tag,value=T:Fold(5)
                assert(tag==1 and value==6 and T.Fold(1,2)==2)
                assert(not pcall(T.Fold,{},1))
            ");
            Check(stack==XLua.LuaDLL.Lua.lua_gettop(State(env)),"overload stack");
#if XZLUA_LINEAR_BINDING
            Check(XZDiagnostics.ArityGroups==groups,"linear control");
#else
            Check(XZDiagnostics.ArityGroups==groups+2,"arity index coverage");
#endif
            env.DoString(@"
                assert(left:Spread(4)==11 and left:Spread(5,4)==9)
                assert(left:Spread('abc',0)==100 and left:Spread('abc',0,3)==101)
                assert(left:Spread(1,2,3)==3 and left:Spread(1,2,3,4,5,6,7,8)==8)
                assert(not pcall(left.Spread,left) and not pcall(left.Spread,left,'abc'))
                for n=12,18 do
                    local args={}
                    for i=1,n do args[i]=i end
                    assert(left:Spread('abc',0,table.unpack(args))==100+n)
                    args[n]=false
                    assert(not pcall(left.Spread,left,'abc',0,table.unpack(args)))
                end
            ");
            Check(stack==XLua.LuaDLL.Lua.lua_gettop(State(env)),"params overflow stack");
#if XZLUA_LINEAR_BINDING
            Check(XZDiagnostics.ArityGroups==groups,"linear variadic control");
#else
            Check(XZDiagnostics.ArityGroups==groups+3,"variadic index coverage");
#endif
        }

        // Run inside each of two independent environments. Count actual value
        // consumption, not matches, so discarded candidates cannot pass this test.
        static void CheckedInputs(LuaEnv env, ScaleLeft left)
        {
            env.Global.Set("otherLeft", new ScaleLeft { Value=8 });
            env.Global.Set("otherRight", new ScaleRight { Value=2 });
            env.Global.Set("rejected", new ScaleLeft { Value=-1 });
            long before = XZDiagnostics.ReusedInputs;
            int top = XLua.LuaDLL.Lua.lua_gettop(State(env));
            env.DoString(@"
                local T = CS.XZControl.ScaleLeft
                assert(T.Four(left,right,otherLeft,otherRight)==2775)
                assert(T:Four(otherLeft,otherRight,left,right)==-2472)
                assert(not pcall(T.Four,left,right,otherLeft,left))
                assert(left:Branch(left,right)==2)
                assert(left:Branch(left,otherLeft)==8)
                local a,b=left:Pair(otherLeft)
                assert(a==1 and b==8)
                left:Set(otherLeft)
            ");
            Check(left.Runs==8 && XZDiagnostics.ReusedInputs-before==12,"typed inputs and losing candidate");
            env.DoString(@"
                assert(left:Read(nil,0)==-1)
                assert(left:Read({Value=11},0)==11)
                assert(not pcall(left.Read,left,right,0))
                assert(not pcall(left.Read,right,left,0))
                assert(not pcall(left.Read,left,rejected,0))
                assert(left:Read(otherLeft,0)==8)
            ");
            Check(XZDiagnostics.ReusedInputs-before==14,"conversion, rejection and recovery");
            left.Nested = () => {
                left.Nested = null;
                env.DoString("assert(left:Read(left,0)==5)");
            };
            env.DoString("assert(left:Read(otherLeft,0)==8)");
            Check(XZDiagnostics.ReusedInputs-before==16,"nested checked input");
            env.DoString(@"
                for i=1,16 do
                    assert(left:FastRead(otherLeft)==8 and left:FastRead(left)==5)
                end
                assert(left:FastRead(nil)==-1 and left:FastRead({Value=11})==11)
                assert(not pcall(left.FastRead,left,right))
                assert(not pcall(left.FastRead,left,rejected))
                assert(left:FastRead(otherLeft)==8)
            ");
            Check(top==XLua.LuaDLL.Lua.lua_gettop(State(env)),"checked input stack");
        }

        static void Routes(LuaEnv env, ScaleLeft left)
        {
            int top = XLua.LuaDLL.Lua.lua_gettop(State(env));
            env.DoString(@"
                assert(left:RouteSum(42)==11 and left:RouteSum(42,8)==50)
                assert(left:RouteSum(1,2,3)==14 and left:RouteSum('a',4,2,3)==10)
            ");
            int[] first = left.HeldTail;
#if (XZLUA_STANDARD_HOST || XZLUA_VM) && !UNITY_EDITOR && !XZLUA_LEGACY_SLOTS
            ulong frames = XZDiagnostics.xzlua_layout_count(State(env),8);
#endif
            env.DoString(@"
                local f=left.RouteSum
                local function tail(...) return f(left,...) end
                assert(tail(31)==0 and tail(-1,21)==20 and tail(3,2,1)==10)
                assert(tail('é',5,-12,8)==2)
            ");
#if (XZLUA_STANDARD_HOST || XZLUA_VM) && !UNITY_EDITOR && !XZLUA_LEGACY_SLOTS
            Check(XZDiagnostics.xzlua_layout_count(State(env),8)==frames+4,"selected native routes");
#endif
            Check(!ReferenceEquals(first,left.HeldTail) && first.Length==2 && first[0]==2 && first[1]==3 &&
                  left.HeldTail[0]==-12 && left.HeldTail[1]==8,"retained params arrays");
            int attempts = left.RouteAttempts;
            env.DoString(@"
                local f=left.RouteSum
                assert(not pcall(f,left,-99))
                assert(not pcall(f,left,'err',-99,1,2))
                assert(not pcall(f,right,42))
                assert(not pcall(f,left,42,nil))
            ");
            Check(left.RouteAttempts==attempts+2,"exceptions may not retry");
            bool strict = env.StrictParams;
            try
            {
                env.StrictParams=true;
                env.DoString(@"
                    assert(not pcall(left.RouteSum,left,'x',1,2,'3'))
                    assert(left:RouteSum('x',1)==2 and left:RouteSum('x',2)==3)
                    assert(left:RouteSum('x',1,2,3)==7 and left:RouteSum(32)==1)
                    local args={}
                    for i=1,25 do args[i]=i end
                    assert(left:RouteSum('x',1,table.unpack(args))==327)
                ");
            }
            finally { env.StrictParams=strict; }
            Check(top==XLua.LuaDLL.Lua.lua_gettop(State(env)),"route stack");
        }

        static void ActionChecks(LuaEnv env)
        {
            int top = XLua.LuaDLL.Lua.lua_gettop(State(env));
            var target = new ScaleLeft();
            env.Global.Set("receiver",target);
            env.DoString(@"
                assert(not pcall(receiver.PutFloat,receiver,-99))
                receiver:PutFloat(1.25)
                receiver:PutDouble(0.5)
                receiver:Advance()
                receiver:PutInt(1)
            ");
            Check(target.Calls==5 && target.LastFloat==1.25f && target.LastDouble==0.5,"first action");
#if (XZLUA_STANDARD_HOST || XZLUA_VM) && !UNITY_EDITOR && !XZLUA_LEGACY_SLOTS
            ulong frames = XZDiagnostics.xzlua_layout_count(State(env),8);
#endif
            env.DoString(@"
                local f=receiver.PutFloat
                f(receiver,16777217)
                receiver:PutDouble(9007199254740991)
                receiver:Advance()
                receiver:PutInt(-2147483648)
            ");
            Check(target.Calls==9 && target.LastFloat==16777216f && target.LastDouble==9007199254740991d
                  && target.Value==int.MinValue,"numeric action precision");
#if (XZLUA_STANDARD_HOST || XZLUA_VM) && !UNITY_EDITOR && !XZLUA_LEGACY_SLOTS
            Check(XZDiagnostics.xzlua_layout_count(State(env),8)==frames+4,"native numeric actions");
#endif
            env.DoString(@"
                local f=receiver.PutFloat
                assert(not pcall(f,receiver,-99))
                assert(not pcall(f,right,10))
                assert(not pcall(f,receiver,{}))
                f(receiver,-0.0)
                receiver:PutDouble(0/0)
                local t=CS.XZControl.ScaleLeft
                assert(not pcall(t,1))
                local o=t()
                o.Value=27
                assert(o.Value==27)
            ");
            Check(target.Calls==12 && float.IsNegativeInfinity(1f/target.LastFloat) &&
                  double.IsNaN(target.LastDouble),"action fallback and single execution");
            // Publishing an auto-property activates a previously deferred
            // closure. Correct values alone cannot distinguish a silent miss.
#if XZLUA_STANDARD_HOST && !UNITY_EDITOR && !XZLUA_LEGACY_SLOTS
            ulong accesses = XZDiagnostics.xzlua_layout_count(State(env),0);
#endif
            env.DoString("receiver.AutoValue=42 assert(receiver.AutoValue==42)");
            Check(target.AutoValue==42,"property receiver");
#if XZLUA_STANDARD_HOST && !UNITY_EDITOR && !XZLUA_LEGACY_SLOTS
            Check(XZDiagnostics.xzlua_layout_count(State(env),0)==accesses+2,"native property read and write");
#endif
            Check(top==XLua.LuaDLL.Lua.lua_gettop(State(env)),"action stack");
        }

        static void CheckStorage(LuaEnv env)
        {
            var pool = new ObjectPool();
            var marker = new object();
            for (int i=0; i<8193; ++i) Check(pool.Add(marker)==i,"initial slot");
            for (int i=0; i<8192; ++i) Check(ReferenceEquals(pool.Remove(i),marker),"remove");
            Check(ReferenceEquals(pool.Get(8192),marker),"stable sparse slot");
            Check(!pool.TryGetValue(2048,out _),"released page");
            int next = pool.Add(marker);
            Check(next!=8192 && ReferenceEquals(pool.Replace(next,null),marker),"replace");
            Check(pool.TryGetValue(next,out var cleared) && cleared==null,"allocated null");
            pool.Remove(next);
            pool.Remove(next);
            Check(!pool.TryGetValue(next,out _),"double removal");
            pool.Clear();
            Check(pool.Add(marker)==0 && !pool.TryGetValue(8192,out _),"reset");

            int attempts=CatalogFailure.Attempts;
            int top=XLua.LuaDLL.Lua.lua_gettop(State(env));
            env.DoString(@"
                local t=CS.XZControl.CatalogTarget
                local x,y=t(),t()
                assert(not pcall(t,1))
                assert(rawequal(x.Add,y.Add))
                assert(not rawequal(x.Add,right.Move))
                local add=x.Add
                collectgarbage('collect')
                add(x,2.75)
                x:Increment()
                assert(x:Get()==3 and x:ByRef(5)==8)
                assert(not pcall(add,right,1))
                assert(not pcall(add,x,{}))
                local ok,err=pcall(x.Throw,x,1.0)
                assert(not ok and string.find(tostring(err),'catalog failed',1,true))
                assert(x.Value==4)
                x:Clear()
                x:Optional()
                assert(x.Value==4 and y.Value==0)
                local hits=0
                local h=function() hits=hits+1 end
                x:Changed('+',h)
                x:Fire()
                x:Changed('-',h)
                x:Fire()
                assert(hits==1)
                local ok=pcall(CS.XZControl.CatalogFailure)
                assert(not ok)
                local held={}
                for i=1,5000 do held[i]=t() end
                survivor=held[5000]
                survivor.Value=2026
                held=nil
                collectgarbage('collect')
            ");
            env.FullGc();
            env.Tick();
            env.DoString("assert(survivor.Value==2026) survivor:Increment() assert(survivor.Value==2027) survivor=nil");
            Check(CatalogFailure.Attempts==attempts+1,"constructor exception retried");
            Check(top==XLua.LuaDLL.Lua.lua_gettop(State(env)),"storage stack");
        }

        internal static void Run()
        {
            using (var first = new LuaEnv())
            {
                var subject = new ScaleLeft();
                Exercise(first,subject);
                CheckedInputs(first,subject);
                Routes(first,subject);
                ActionChecks(first);
                CheckStorage(first);
                using (var second = new LuaEnv())
                {
                    var other = new ScaleLeft();
                    Exercise(second,other);
                    CheckedInputs(second,other);
                    Routes(second,other);
                    ActionChecks(second);
                    CheckStorage(second);
                }
                Debug.Log("XZSTORAGE|2|ok");
                Debug.Log("XZACTIONS|2|ok");
                Debug.Log("XZROUTES|2|ok");
                Debug.Log("XZINPUTS|2|32");
                first.DoString("move(left,2) assert(left.Value==7 and calls==1)");
                Check(subject.Value==7,"second environment affected first");
            }
            Debug.Log("XZBINDING|2|ok");
        }
    }
}
