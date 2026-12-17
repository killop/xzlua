"""Regression suite covering ALL 27 Round-3 core-runtime audit findings (T01-T27)
plus the structural C#->Lua stack-guard static lint gate:
  1. Static architecture lint gate: every public C#->Lua entry point with lua_gettop/load_error_func/pcall_prepare
     must restore Lua stack top inside `finally` or `using (new TableFrame(...))`.
  2. Default 3-engine (D+/E1/E2) semantic matrix with EnableNativeFastPath ON & OFF:
     T01, T02, T03, T04, T05, T06, T07, T09, T10, T11, T12, T13, T14, T15, T16, T17, T18, T22, T23, T24, T25.
  3. Non-THREAD_SAFE / non-HOTFIX_ENABLE runtime matrix (E1): T08 interleaved GetKeys/GetKeys<T>.
  4. Special build-macro runtime matrix (E1):
     - UNITY_EDITOR non-Gen CodeEmit: T19 (params byte[]), T20 (plain Item property + indexers)
     - NATIVE_LUA_PUSHSTRING: T21 (NUL-embedded UTF-8 keys)
     - HOTFIX_ENABLE: T26 (InParams<T>(null))
  5. T27 documentation & default boxed Vector3:Set(...) parity check.
"""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import csc_matrix
import funplus_upm
import managed_runtime_torture as mrt
import patchset
import upstream
from workdirs import scratch


EXT_ASM_CS = r'''
namespace ExtGame
{
    public class Item
    {
        public int Id = 77;
    }
}
'''


DRIVER_CS = r'''
using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using UnityEngine;
using XLua;
using LuaAPI = XLua.LuaDLL.Lua;

#if !UNITY_EDITOR
namespace XLua
{
    public sealed class XZLuaModule : SignatureCalls
    {
        protected override int Protocol => ProtocolVersion;
        protected override bool ArrayGet(Type type, IntPtr L, ObjectTranslator translator, object obj, int index) => false;
        protected override bool ArraySet(Type type, IntPtr L, ObjectTranslator translator, object obj, int arrayIdx, int objIdx) => false;
        protected override Dictionary<Type, IEnumerable<MethodInfo>> Extensions() => new Dictionary<Type, IEnumerable<MethodInfo>>();
        protected override void Initialize(LuaEnv env, ObjectTranslator translator) { }
        protected override DelegateBridge NewBridge(int reference, LuaEnv env) => new DelegateBridge(reference, env);
        protected override void Find(ref Lookup q)
        {
            if (q.Kind == Operation.Static && q.Owner == typeof(Rev27.ScalarLab) &&
                q.A == typeof(int) && q.B == typeof(int) && q.C == null && q.Result == typeof(int))
            {
                q.Factory = Function<int, int, int>;
                q.Found = true;
            }
        }
    }
}
#endif

namespace Rev27
{
    public enum Mode { None = 0, Alpha = 1, Beta = 2 }

    public class ConfigDto
    {
        public Mode One;
        public List<Mode> Modes;
    }

    public static class ScalarLab
    {
        public static int Add(int a, int b) => a + b;
    }

    public class CrossIndexerBox
    {
        public float a;
        public int b;
        public float this[int k] { get => a; set => a = value; }
        public int this[double k] { get => b; set => b = value; }
    }

    public class StrictIndexerBox
    {
        public float a;
        public string s;
        public float this[int k] { get => a; set => a = value; }
        public string this[object k] { get => s; set => s = value; }
    }

    public static class OutParamLab
    {
        public static int Fill([Out] int[] a)
        {
            if (a == null) return -1;
            return a[0] = 42;
        }
        public static int FillOut(out int[] a)
        {
            a = new[] { 99 };
            return 1;
        }
        public static int FillRef(ref int[] a)
        {
            int prev = a != null && a.Length > 0 ? a[0] : -1;
            a = new[] { prev + 10 };
            return prev;
        }
        public static int[] MakeArray() => new int[1];
    }

    public class RefItem
    {
        public string Tag;
        public RefItem(string tag) { Tag = tag; }
    }

    public class FieldProbe
    {
        public int X;
        public static int Y;
        public static T IdA<T>(T x) => x;
        public static T IdB<T>(T x) => x;
    }

    public class DupSourceHost : ILuaEventSource
    {
        private Action handlers;
        public int RemoveCalls;
        public int ListenerCount => handlers == null ? 0 : handlers.GetInvocationList().Length;
        public event Action E
        {
            add { handlers += value; }
            remove
            {
                handlers -= value;
                ++RemoveCalls;
                if (RemoveCalls == 1) throw new InvalidOperationException("throw after detach");
            }
        }
        public bool TryGetEventListeners(string name, out Delegate listeners)
        {
            if (name == nameof(E)) { listeners = handlers; return true; }
            listeners = null;
            return false;
        }
    }

    public class SyncNotifyHost
    {
        private Action<string> hold;
        private Action<string> ready;
        public int ReadyRemoveCalls;
        public bool ThrowOnAdd;
        public event Action<string> Hold
        {
            add { hold += value; }
            remove { hold -= value; }
        }
        public event Action<string> Ready
        {
            add
            {
                if (ThrowOnAdd) throw new InvalidOperationException("add boom");
                ready += value;
                value?.Invoke("go");
            }
            remove
            {
                ready -= value;
                ++ReadyRemoveCalls;
            }
        }
        public int ReadyCount => ready == null ? 0 : ready.GetInvocationList().Length;
    }

    public class AliasBase
    {
        public int Ping() => 777;
    }

    public class AliasDerived : AliasBase
    {
    }

    public class ExtHost
    {
        public int Pick() => 1;
        private int Secret() => 99;
    }

    public static class ExtHostExtensions
    {
        public static int Pick(this ExtHost f, int n) => n;
    }

    public struct PlainPoint
    {
        public int X;
    }

    public static class Overload27Lab
    {
        public static string PickDec(decimal d) => "dec:" + d;
        public static string PickDec(object o) => "obj:" + o;

        public static string PickFlt(float f) => "flt:" + f;
        public static string PickFlt(double d, int a = 0, int b = 0) => "dbl:" + (d > 0.0 ? "pos" : "zero");

        public static int[] Values() => new[] { 1, 2 };
        public static int Count(params int[] xs) => xs == null ? -1 : xs.Length;
    }

    public static class Driver
    {
        static void Assert(bool cond, string msg)
        {
            if (!cond) throw new Exception("ASSERT FAILED: " + msg);
        }

        static IntPtr GetL(LuaEnv env) =>
            (IntPtr)typeof(LuaEnv).GetProperty("L", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(env);

        static ObjectTranslator GetTr(LuaEnv env) =>
            (ObjectTranslator)typeof(LuaEnv).GetField("translator", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(env);

        static Type CallFindType(ObjectTranslator tr, string name) =>
            (Type)typeof(ObjectTranslator).GetMethod("FindType", BindingFlags.Instance | BindingFlags.NonPublic).Invoke(tr, new object[] { name, false });

        static FieldInfo ExtMapField =>
            typeof(LuaEnv).Assembly.GetType("XLua.InternalGlobals").GetField("extensionMethodMap", BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic);

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunT11Helper(LuaEnv env)
        {
            LuaTable t = env.NewTable();
            t.Set("payload", new object[] { env.Global.Get<Action<string>>("onDone") });
        }

        public static int Main(string[] args)
        {
            GC.KeepAlive(typeof(System.MonoType));
            string mode = args.Length > 0 ? args[0] : "default";
            bool fast = args.Length <= 1 || args[1] != "0";
            var results = new Dictionary<string, string>();

            if (mode == "default")
            {
                try
                {
                    XZRuntimeOptions.EnableNativeFastPath = fast;
                    RunT01(results);
                    RunT02(results);
                    RunT03(results);
                    RunT04(results);
                    RunT05(results);
                    RunT06(results);
                    RunT07(results);
                    RunT09(results);
                    RunT10(results);
                    RunT11(results);
                    RunT12(results);
                    RunT13(results);
                    RunT14(results);
                    RunT15(results);
                    RunT16(results);
                    RunT17(results);
                    RunT18(results);
                    RunT22(results);
                    RunT23(results);
                    RunT24(results);
                    RunT25(results);
                    RunT27DefaultBoxed(results);
                }
                finally
                {
                    XZRuntimeOptions.EnableNativeFastPath = true;
                }
            }
#if !THREAD_SAFE && !HOTFIX_ENABLE
            else if (mode == "nothreadsafe")
            {
                XZRuntimeOptions.EnableNativeFastPath = fast;
                RunT08(results);
            }
#endif
#if UNITY_EDITOR
            else if (mode == "editor_codeemit")
            {
                XZRuntimeOptions.EnableNativeFastPath = fast;
                RunT19T20(results);
            }
#endif
#if NATIVE_LUA_PUSHSTRING
            else if (mode == "native_pushstring")
            {
                XZRuntimeOptions.EnableNativeFastPath = fast;
                RunT21(results);
            }
#endif
#if HOTFIX_ENABLE
            else if (mode == "hotfix")
            {
                XZRuntimeOptions.EnableNativeFastPath = fast;
                RunT26(results);
            }
#endif
            else
            {
                throw new InvalidOperationException("Unsupported mode: " + mode);
            }

            Console.WriteLine("PASS_COUNT=" + results.Count);
            return 0;
        }

        static void RunT01(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                GetTr(env).RegisterCaster<int>((IntPtr L, int idx, out int val) => { val = 10; });
                var r = env.DoString(@"
                    local P = CS.Rev27.ScalarLab
                    local out = {}
                    for i = 1, 8 do out[i] = P.Add(1, 2) end
                    return table.concat(out, ',')
                ");
                Assert((string)r[0] == "20,20,20,20,20,20,20,20", "T01 expected all 20, got " + r[0]);
            }
            res["T01"] = "ok";
        }

        static void RunT02(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var box = new CrossIndexerBox();
                env.Global.Set("box", box);
                var r1 = env.DoString("box[1] = 7; return box[1], box.a, box.b");
                Assert(Convert.ToDouble(r1[0]) == 7.0 && Convert.ToDouble(r1[1]) == 7.0 && Convert.ToInt32(r1[2]) == 0,
                    $"T02 int key write mismatched: {r1[0]},{r1[1]},{r1[2]}");
                var r2 = env.DoString("box[1] = 7.5; return box[1], box.a, box.b");
                Assert(Convert.ToDouble(r2[0]) == 7.5 && Convert.ToDouble(r2[1]) == 7.5 && Convert.ToInt32(r2[2]) == 0,
                    $"T02 float value write mismatched: {r2[0]},{r2[1]},{r2[2]}");
                var r3 = env.DoString("box[1.5] = 9; return box[1.5], box.a, box.b");
                Assert(Convert.ToInt32(r3[0]) == 9 && Convert.ToDouble(r3[1]) == 7.5 && Convert.ToInt32(r3[2]) == 9,
                    $"T02 double key write mismatched: {r3[0]},{r3[1]},{r3[2]}");

                var sbox = new StrictIndexerBox();
                env.Global.Set("sbox", sbox);
                var r4 = env.DoString("local ok = pcall(function() sbox[1] = 'bad' end); return ok, sbox.a, sbox.s");
                Assert(!(bool)r4[0] && Convert.ToDouble(r4[1]) == 0.0 && r4[2] == null,
                    "T02 bad value for int indexer must fail instead of falling through to object indexer");
            }
            res["T02"] = "ok";
        }

        static void RunT03(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                env.DoString("cfg = { One = 'Alpha', Modes = { 'Alpha', 0 } }");
                var cfg = env.Global.Get<ConfigDto>("cfg");
                Assert(cfg.One == Mode.Alpha, "T03 One != Alpha");
                Assert(cfg.Modes != null && cfg.Modes.Count == 2 && cfg.Modes[0] == Mode.Alpha && cfg.Modes[1] == Mode.None,
                    "T03 List<Mode> mismatch, count=" + (cfg.Modes?.Count ?? -1));

                env.DoString("d1 = { Alpha = 7 }; d2 = { [1] = 7 }");
                var d1 = env.Global.Get<Dictionary<Mode, int>>("d1");
                var d2 = env.Global.Get<Dictionary<Mode, int>>("d2");
                Assert(d1.Count == 1 && d1[Mode.Alpha] == 7, "T03 d1 mismatch");
                Assert(d2.Count == 1 && d2[Mode.Alpha] == 7, "T03 d2 mismatch");

                env.DoString("badCfg = { One = 'Alpha', Modes = { 'Alpha', 'NoSuchMode' } }");
                int topBefore = LuaAPI.lua_gettop(GetL(env));
                bool threw = false;
                try { env.Global.Get<ConfigDto>("badCfg"); }
                catch (Exception ex) { threw = ex.ToString().Contains("#2"); }
                Assert(threw, "T03 invalid enum element must throw mentioning element #2");
                Assert(LuaAPI.lua_gettop(GetL(env)) == topBefore, "T03 invalid enum cast leaked Lua stack");
            }
            res["T03"] = "ok";
        }

        static void RunT04(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                decimal[] a = { 7m };
                GetTr(env).RegisterCaster<decimal>((IntPtr L, int idx, out decimal val) =>
                {
                    throw new InvalidCastException("reject decimal");
                });
                env.Global.Set("a", a);
                var r = env.DoString("return pcall(function() a[0] = 42 end)");
                Assert(!(bool)r[0], "T04 expected pcall false");
                Assert(a[0] == 7m, "T04 array element mutated after failed cast: " + a[0]);
            }
            using (var env = new LuaEnv())
            {
                decimal[] a = { 7m };
                int calls = 0;
                GetTr(env).RegisterCaster<decimal>((IntPtr L, int idx, out decimal val) =>
                {
                    ++calls;
                    val = (decimal)LuaAPI.lua_tonumber(L, idx) + 100m;
                });
                env.Global.Set("a", a);
                env.DoString("a[0] = 42");
                Assert(calls == 1 && a[0] == 142m, $"T04 caster calls={calls}, a[0]={a[0]}");
            }
            res["T04"] = "ok";
        }

        static void RunT05(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r1 = env.DoString("local P = CS.Rev27.OutParamLab; local a = P.MakeArray(); local r = P.Fill(a); return r, a[0]");
                Assert(Convert.ToInt32(r1[0]) == 42 && Convert.ToInt32(r1[1]) == 42,
                    $"T05 [Out] by-value array got {r1[0]},{r1[1]}");

                var r2 = env.DoString("local P = CS.Rev27.OutParamLab; local r, arr = P.FillOut(); return r, arr[0]");
                Assert(Convert.ToInt32(r2[0]) == 1 && Convert.ToInt32(r2[1]) == 99,
                    $"T05 out int[] got {r2[0]},{r2[1]}");

                var r3 = env.DoString("local P = CS.Rev27.OutParamLab; local a = P.MakeArray(); a[0] = 5; local r, b = P.FillRef(a); return r, b[0]");
                Assert(Convert.ToInt32(r3[0]) == 5 && Convert.ToInt32(r3[1]) == 15,
                    $"T05 ref int[] got {r3[0]},{r3[1]}");
            }
            res["T05"] = "ok";
        }

        static void RunT06(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var tr = GetTr(env);
                var L = GetL(env);
                var a = new RefItem("a");
                var b = new RefItem("b");
                int top = LuaAPI.lua_gettop(L);
                try
                {
                    tr.Push(L, a);
                    tr.Update(L, -1, b);
                    tr.Push(L, a);
                    object actualA = tr.GetObject(L, -1, typeof(object));
                    Assert(ReferenceEquals(actualA, a), "T06 Push(a) after Update(b) returned wrong object!");
                    object actualB = tr.GetObject(L, -2, typeof(object));
                    Assert(ReferenceEquals(actualB, b), "T06 updated slot does not hold b!");
                }
                finally { LuaAPI.lua_settop(L, top); }
            }
            res["T06"] = "ok";
        }

        static void RunT07(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var box = new FieldProbe();
                env.Global.Set("b", box);
                // Warm up fields, generic alias, AND scalar direct call BEFORE RegisterCaster<int>
                env.DoString("P = CS.Rev27.FieldProbe; S = CS.Rev27.ScalarLab; b.X = 1; P.Y = 2; assert(S.Add(1, 2) == 3 and S.Add(1, 2) == 3)");
                var mA = typeof(FieldProbe).GetMethod("IdA").MakeGenericMethod(typeof(int));
                var mB = typeof(FieldProbe).GetMethod("IdB").MakeGenericMethod(typeof(int));
                env.Global.Set("mA", mA);
                env.Global.Set("mB", mB);
                env.DoString("fnA_old = xlua.tofunction(mA); assert(fnA_old(1) == 1)");

                GetTr(env).RegisterCaster<int>((IntPtr L, int idx, out int val) => { val = 107; });
                env.DoString("b.X = 7; P.Y = 7");
                Assert(box.X == 107 && FieldProbe.Y == 107, $"T07 field caster mismatch: X={box.X}, Y={FieldProbe.Y}");
                var rAdd = env.DoString("return S.Add(1, 2)");
                Assert(Convert.ToInt32(rAdd[0]) == 214, "T07 post-bind scalar fast path not invalidated: " + rAdd[0]);

                GetTr(env).RegisterCaster<int>((IntPtr L, int idx, out int val) => { val = 42; });
                var rFn = env.DoString("local fA = xlua.tofunction(mA); local fB = xlua.tofunction(mB); return fnA_old(1), fA(1), fB(1)");
                Assert(Convert.ToInt32(rFn[0]) == 42 && Convert.ToInt32(rFn[1]) == 42 && Convert.ToInt32(rFn[2]) == 42,
                    $"T07 alias caster mismatch: {rFn[0]},{rFn[1]},{rFn[2]}");
            }
            res["T07"] = "ok";
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunT09Body(LuaEnv envA, LuaEnv envB)
        {
            var t = envA.NewTable();
            var f = envA.LoadString("return ...");
            var m = envB.NewTable();
            var dead = envA.NewTable();
            dead.Dispose();
            var act = envA.LoadString("return ...").Cast<Action<LuaTable>>();
            var fn = envA.LoadString("return 'ok'").Cast<Func<LuaTable, string>>();

            Action<Action, string> checkZeroLeak = (call, name) =>
            {
                int before = LuaAPI.lua_gettop(GetL(envA));
                bool threw = false;
                try { call(); }
                catch (Exception) { threw = true; }
                int after = LuaAPI.lua_gettop(GetL(envA));
                Assert(threw, "T09 expected throw on " + name);
                Assert(after == before, $"T09 stack leak on {name}: before={before}, after={after}");
            };

            checkZeroLeak(() => t.SetMetaTable(m), "SetMetaTable(crossEnv)");
            checkZeroLeak(() => t.SetMetaTable(dead), "SetMetaTable(disposed)");
            checkZeroLeak(() => f.Action(m), "LuaFunction.Action<T>(crossEnv)");
            checkZeroLeak(() => f.Action(dead), "LuaFunction.Action<T>(disposed)");
            checkZeroLeak(() => f.Action(m, 1), "LuaFunction.Action<T1,T2>(crossEnv)");
            checkZeroLeak(() => f.Func<LuaTable, int>(m), "LuaFunction.Func<T,R>(crossEnv)");
            checkZeroLeak(() => f.Func<LuaTable, int, int>(m, 1), "LuaFunction.Func<T1,T2,R>(crossEnv)");
            checkZeroLeak(() => act(m), "DelegateBridge.Action<LuaTable>(crossEnv)");
            checkZeroLeak(() => act(dead), "DelegateBridge.Action<LuaTable>(disposed)");
            checkZeroLeak(() => fn(m), "DelegateBridge.Func<LuaTable,string>(crossEnv)");
            t.Dispose();
            f.Dispose();
            m.Dispose();
        }

        static void RunT09(Dictionary<string, string> res)
        {
            using (var envA = new LuaEnv())
            using (var envB = new LuaEnv())
            {
                RunT09Body(envA, envB);
                GC.Collect();
                GC.WaitForPendingFinalizers();
            }
            res["T09"] = "ok";
        }

        static void RunT10(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                env.StopGc();
                env.DoString("setmetatable({}, { __gc = function() error('gc_boom') end })");
                int before = LuaAPI.lua_gettop(GetL(env));
                bool threw = false;
                try { env.FullGc(); }
                catch (LuaException) { threw = true; }
                int after = LuaAPI.lua_gettop(GetL(env));
                Assert(threw, "T10 FullGc should throw LuaException");
                Assert(after == before, $"T10 FullGc leaked stack: before={before}, after={after}");
                Assert(!(bool)env.DoString("return collectgarbage('isrunning')")[0], "T10 FullGc unpaused stopped GC");

                // Test GcStep preserves paused state even when __gc throws, and returns bool cleanly when normal
                env.DoString("setmetatable({}, { __gc = function() error('step_boom') end })");
                int b2 = LuaAPI.lua_gettop(GetL(env));
                bool stepThrew = false;
                for (int i = 0; i < 64 && !stepThrew; ++i)
                {
                    try { env.GcStep(100); }
                    catch (LuaException) { stepThrew = true; }
                }
                int a2 = LuaAPI.lua_gettop(GetL(env));
                Assert(stepThrew, "T10 GcStep should surface __gc error");
                Assert(a2 == b2, $"T10 GcStep leaked stack: before={b2}, after={a2}");
                Assert(!(bool)env.DoString("return collectgarbage('isrunning')")[0], "T10 GcStep unpaused stopped GC after error");
                Assert(Convert.ToInt32(env.DoString("return 42")[0]) == 42, "T10 env broken after GC error");
            }
            res["T10"] = "ok";
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunT11ControlReject(LuaEnv env2)
        {
            var held = env2.Global.Get<Action<string>>("onDone");
            bool rejected = false;
            try { env2.Dispose(); }
            catch (InvalidOperationException ex) { rejected = ex.Message.Contains("C# callback"); }
            Assert(rejected, "T11 control failed: strongly held delegate did not reject Dispose");
            GC.KeepAlive(held);
        }

        static void RunT11(Dictionary<string, string> res)
        {
            var env = new LuaEnv();
            env.DoString("function onDone(x) return x end");
            RunT11Helper(env);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            // Must succeed on FIRST Dispose without requiring manual env.Tick()!
            env.Dispose();

            // Control: strongly-held callback MUST still throw on Dispose!
            var env2 = new LuaEnv();
            env2.DoString("function onDone(x) return x end");
            RunT11ControlReject(env2);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            env2.Dispose();
            res["T11"] = "ok";
        }

        static void RunT12(Dictionary<string, string> res)
        {
            var host = new DupSourceHost();
            var env = new LuaEnv();
            env.Global.Set("p", host);
            env.DoString("local f = function() end; p:E('+', f); p:E('+', f)");
            Assert(host.ListenerCount == 2, "T12 expected 2 listeners");
            bool firstRejected = false;
            try { env.Dispose(); }
            catch (InvalidOperationException) { firstRejected = true; }
            Assert(firstRejected && host.RemoveCalls == 1 && host.ListenerCount == 1,
                $"T12 after 1st dispose: rejected={firstRejected}, calls={host.RemoveCalls}, count={host.ListenerCount}");
            env.Dispose();
            Assert(host.RemoveCalls == 2 && host.ListenerCount == 0,
                $"T12 after retry dispose: calls={host.RemoveCalls}, count={host.ListenerCount}");
            res["T12"] = "ok";
        }

        static void RunT13(Dictionary<string, string> res)
        {
            var host = new SyncNotifyHost();
            var env = new LuaEnv();
            env.Global.Set("p", host);
            env.DoString(@"
                local f
                f = function(i) p:Ready('-', f) end
                p:Hold('+', f)
                p:Ready('+', f)
            ");
            Assert(host.ReadyRemoveCalls == 1 && host.ReadyCount == 0,
                $"T13 after script: removes={host.ReadyRemoveCalls}, count={host.ReadyCount}");
            // Also verify throwing add leaves no phantom record
            host.ThrowOnAdd = true;
            var r = env.DoString("return pcall(function() p:Ready('+', function(i) end) end)");
            Assert(!(bool)r[0], "T13 expected throwing add to fail");
            env.Dispose();
            Assert(host.ReadyRemoveCalls == 1, "T13 Dispose double-removed: " + host.ReadyRemoveCalls);
            res["T13"] = "ok";
        }

        static void RunT14(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                int loaderCalls = 0;
                var tr = GetTr(env);
                env.Alias(typeof(AliasBase), typeof(AliasDerived).FullName);
                tr.DelayWrapLoader(typeof(AliasBase), (IntPtr L) =>
                {
                    ++loaderCalls;
                    if (loaderCalls == 1)
                    {
                        tr.GetTypeId(L, typeof(AliasDerived));
                        throw new InvalidOperationException("first load boom");
                    }
                    Utils.ReflectionWrap(L, typeof(AliasBase), false);
                });

                bool threw = false;
                try { tr.GetTypeId(GetL(env), typeof(AliasDerived)); }
                catch (InvalidOperationException) { threw = true; }
                Assert(threw && loaderCalls == 1, $"T14 1st load: threw={threw}, calls={loaderCalls}");

                int tid = tr.GetTypeId(GetL(env), typeof(AliasDerived));
                Assert(tid > 0 && loaderCalls == 2, $"T14 2nd load: tid={tid}, calls={loaderCalls}");
                env.Global.Set("d", new AliasDerived());
                var r = env.DoString("return d:Ping()");
                Assert(Convert.ToInt32(r[0]) == 777, "T14 d:Ping() failed: " + r[0]);
            }
            res["T14"] = "ok";
        }

        static void RunT15(Dictionary<string, string> res)
        {
            var prevExt = (Dictionary<Type, IEnumerable<MethodInfo>>)ExtMapField.GetValue(null);
            try
            {
                var map = prevExt != null
                    ? new Dictionary<Type, IEnumerable<MethodInfo>>(prevExt)
                    : new Dictionary<Type, IEnumerable<MethodInfo>>();
                map[typeof(ExtHost)] = new[] { typeof(ExtHostExtensions).GetMethod("Pick") };
                ExtMapField.SetValue(null, map);

                using (var env = new LuaEnv())
                {
                    env.Global.Set("f", new ExtHost());
                    var r1 = env.DoString("return f:Pick(), f:Pick(2)");
                    Assert(Convert.ToInt32(r1[0]) == 1 && Convert.ToInt32(r1[1]) == 2, "T15 before private_accessible failed");
                    env.DoString("xlua.private_accessible(CS.Rev27.ExtHost)");
                    var r2 = env.DoString("return f:Pick(), f:Pick(2), f:Secret()");
                    Assert(Convert.ToInt32(r2[0]) == 1 && Convert.ToInt32(r2[1]) == 2 && Convert.ToInt32(r2[2]) == 99,
                        $"T15 after private_accessible failed: {r2[0]},{r2[1]},{r2[2]}");
                }
            }
            finally
            {
                ExtMapField.SetValue(null, prevExt);
            }
            res["T15"] = "ok";
        }

        static void RunT16(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    local P = CS.Rev27.PlainPoint
                    local ok0, v0 = pcall(P)
                    local ok1 = pcall(P, 7)
                    local ok2 = pcall(P, nil)
                    return ok0, v0.X, ok1, ok2
                ");
                Assert((bool)r[0] && Convert.ToInt32(r[1]) == 0 && !(bool)r[2] && !(bool)r[3],
                    $"T16 struct ctor check failed: {r[0]},{r[1]},{r[2]},{r[3]}");
            }
            res["T16"] = "ok";
        }

        static void RunT17(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r1 = env.DoString("return CS.Rev27.Overload27Lab.PickDec(1e100)");
                Assert(((string)r1[0]).StartsWith("obj:"), "T17 decimal overflow picked wrong overload: " + r1[0]);
                var r2 = env.DoString("return CS.Rev27.Overload27Lab.PickFlt(1e-100)");
                Assert((string)r2[0] == "dbl:pos", "T17 float underflow picked wrong overload: " + r2[0]);
            }
            res["T17"] = "ok";
        }

        static void RunT18(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    assert(uint64.compare(uint64.parse('18446744073709551615'), uint64.parse('0xffffffffffffffff')) == 0)
                    assert(uint64.compare(uint64.parse('077'), uint64.parse('63')) == 0)
                    local bad = {'18446744073709551616', '32xyz', 'oops', '-1', '', '0x'}
                    for i = 1, #bad do
                        local ok = pcall(uint64.parse, bad[i])
                        assert(not ok, 'accepted bad uint64: ' .. bad[i])
                    end
                    return true
                ");
                Assert((bool)r[0], "T18 failed");
            }
            res["T18"] = "ok";
        }

        static void RunT22(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var t = env.NewTable();
                int top0 = LuaAPI.lua_gettop(GetL(env));
                Assert(t.Get<int?>("timeout") == null, "T22 Get<int?> should return null");
                Assert(t.GetInPath<int?>("timeout") == null, "T22 GetInPath<int?> should return null");
                t.Set("timeout", 15);
                Assert(t.Get<int?>("timeout") == 15, "T22 present Get<int?> should return 15");
                Assert(t.GetInPath<int?>("timeout") == 15, "T22 present GetInPath<int?> should return 15");
                bool threwInt = false;
                try { t.Get<int>("missing"); }
                catch (InvalidCastException) { threwInt = true; }
                Assert(threwInt, "T22 non-nullable int missing key must still throw");
                Assert(LuaAPI.lua_gettop(GetL(env)) == top0, "T22 leaked stack");
                t.Dispose();
            }
            res["T22"] = "ok";
        }

        static void RunT23(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                bool added = false;
                env.AddLoader((ref string name) =>
                {
                    if (!added)
                    {
                        added = true;
                        env.AddLoader((ref string n2) =>
                            n2 == "m2" ? System.Text.Encoding.UTF8.GetBytes("return 99") : null);
                    }
                    return null;
                });
                env.AddLoader((ref string name) =>
                    name == "m" ? System.Text.Encoding.UTF8.GetBytes("return 42") : null);

                var r1 = env.DoString("return require('m')");
                Assert(Convert.ToInt32(r1[0]) == 42, "T23 require('m') got " + r1[0]);
                var r2 = env.DoString("return require('m2')");
                Assert(Convert.ToInt32(r2[0]) == 99, "T23 require('m2') got " + r2[0]);
            }
            res["T23"] = "ok";
        }

        static void RunT24(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString("local P = CS.Rev27.Overload27Lab; return P.Count(), P.Count(1, 2), P.Count(P.Values())");
                Assert(Convert.ToInt32(r[0]) == 0 && Convert.ToInt32(r[1]) == 2 && Convert.ToInt32(r[2]) == 2,
                    $"T24 params array failed: {r[0]},{r[1]},{r[2]}");
            }
            res["T24"] = "ok";
        }

        static void RunT25(Dictionary<string, string> res)
        {
            // Ensure ExtGame assembly is loaded in AppDomain
            var itemType = Type.GetType("ExtGame.Item, ExtGameAsm", true);
            Assert(itemType != null, "T25 failed to load ExtGame.Item");
            using (var env = new LuaEnv())
            {
                string nested = "System.Collections.Generic.List`1[System.Collections.Generic.Dictionary`2[System.String,ExtGame.Item]]";
                var resolved = CallFindType(GetTr(env), nested);
                var expected = typeof(List<>).MakeGenericType(typeof(Dictionary<,>).MakeGenericType(typeof(string), itemType));
                Assert(resolved == expected, $"T25 FindType returned {resolved}, expected {expected}");
            }
            res["T25"] = "ok";
        }

        static void RunT27DefaultBoxed(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString("local v = CS.UnityEngine.Vector3(1, 2, 3); v:Set(7, 8, 9); return v.x, v.y, v.z");
                Assert(Convert.ToDouble(r[0]) == 7.0 && Convert.ToDouble(r[1]) == 8.0 && Convert.ToDouble(r[2]) == 9.0,
                    $"T27 default boxed Vector3:Set mismatch: {r[0]},{r[1]},{r[2]}");
            }
            res["T27"] = "ok";
        }

#if !THREAD_SAFE && !HOTFIX_ENABLE
        static void RunT08(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                env.DoString("a = { a = 1 }; b = { b = 1, c = 2 }");
                var ta = env.Global.Get<LuaTable>("a");
                var tb = env.Global.Get<LuaTable>("b");
                using (var x = ta.GetKeys<string>().GetEnumerator())
                using (var y = tb.GetKeys<string>().GetEnumerator())
                {
                    Assert(x.MoveNext() && x.Current == "a", "T08 first x failed");
                    Assert(y.MoveNext(), "T08 first y failed");
                    Assert(!x.MoveNext(), "T08 interleaved x.MoveNext() leaked key from table b: " + x.Current);
                }
                ta.Dispose();
                tb.Dispose();
            }
            res["T08"] = "ok";
        }
#endif

#if UNITY_EDITOR
        [CSharpCallLua]
        public delegate void SendBytes(params byte[] bytes);
        [CSharpCallLua]
        public delegate int SendRawBytes(byte[] bytes);
        [CSharpCallLua]
        public interface IItemBox { int Item { get; set; } }
        [CSharpCallLua]
        public interface IDefaultIdxBox { int this[int i] { get; set; } }
        [CSharpCallLua]
        public interface ICustomIdxBox
        {
            [IndexerName("Slot")]
            int this[string k] { get; set; }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunT19T20Body(LuaEnv env)
        {
            env.DoString(@"
                counts = {}
                function send(...) counts[#counts + 1] = select('#', ...) end
                function sendRaw(s) return type(s) == 'string' and #s or -1 end
                box = { Item = 7 }
                idx = { get_Item = function(self, i) return i * 10 end, set_Item = function(self, i, v) self.last = i + v end }
                cidx = { get_Slot = function(self, k) return #k end, set_Slot = function(self, k, v) self.last = k .. ':' .. v end }
            ");
            var send = env.Global.Get<SendBytes>("send");
            send();
            send(5);
            send(1, 2, 3);
            var raw = env.Global.Get<SendRawBytes>("sendRaw");
            Assert(raw(new byte[] { 10, 20, 30 }) == 3, "T19 normal byte[] should push Lua string");
            var c = env.DoString("return counts[1], counts[2], counts[3]");
            Assert(Convert.ToInt32(c[0]) == 0 && Convert.ToInt32(c[1]) == 1 && Convert.ToInt32(c[2]) == 3,
                $"T19 params byte[] counts mismatch: {c[0]},{c[1]},{c[2]}");

            var box = env.Global.Get<IItemBox>("box");
            Assert(box.Item == 7, "T20 IBox.Item read failed");
            box.Item = 19;
            Assert(box.Item == 19, "T20 IBox.Item write failed");

            var idx = env.Global.Get<IDefaultIdxBox>("idx");
            Assert(idx[3] == 30, "T20 default indexer get failed");
            idx[3] = 4;
            Assert(Convert.ToInt32(env.DoString("return idx.last")[0]) == 7, "T20 default indexer set failed");

            var cidx = env.Global.Get<ICustomIdxBox>("cidx");
            Assert(cidx["abcd"] == 4, "T20 custom-named indexer get failed");
            cidx["hi"] = 9;
            Assert((string)env.DoString("return cidx.last")[0] == "hi:9", "T20 custom-named indexer set failed");
        }

        static void RunT19T20(Dictionary<string, string> res)
        {
            DelegateBridge.Gen_Flag = false;
            using (var env = new LuaEnv())
            {
                RunT19T20Body(env);
                GC.Collect();
                GC.WaitForPendingFinalizers();
            }
            res["T19_T20"] = "ok";
        }
#endif

#if NATIVE_LUA_PUSHSTRING
        static void RunT21(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var t = env.NewTable();
                t.SetInPath("k", 1);
                t.SetInPath("k\0猫", 2);
                Assert(t.Get<int>("k") == 1, "T21 NATIVE_LUA_PUSHSTRING overwrote prefix key 'k'");
                Assert(t.GetInPath<int>("k\0猫") == 2, "T21 NATIVE_LUA_PUSHSTRING lost embedded NUL key");
                t.Dispose();
            }
            res["T21"] = "ok";
        }
#endif

#if HOTFIX_ENABLE
        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunT26Body(LuaEnv env)
        {
            env.DoString("fn = function(...) return select('#', ...) end");
            var bridge = env.Global.Get<DelegateBridge>("fn");
            bridge.InvokeSessionStart();
            bridge.InParams<int>(null);
            bridge.Invoke(1);
            int n0 = bridge.InvokeSessionEndWithResult<int>();
            Assert(n0 == 0, "T26 InParams(null) expected 0, got " + n0);

            // Follow-up session must still work cleanly
            bridge.InvokeSessionStart();
            bridge.InParams(new[] { 10, 20 });
            bridge.Invoke(1);
            int n2 = bridge.InvokeSessionEndWithResult<int>();
            Assert(n2 == 2, "T26 follow-up session expected 2, got " + n2);
        }

        static void RunT26(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                RunT26Body(env);
                GC.Collect();
                GC.WaitForPendingFinalizers();
            }
            res["T26"] = "ok";
        }
#endif
    }
}
'''


def _setup_dotnet_env(work: Path):
    ed = csc_matrix.find_unity_editor_data()
    if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
        return None
    dotnet = ed / 'NetCoreRuntime/dotnet.exe'
    live_pkg = funplus_upm.stage_managed_tree(work / 'live-pkg')
    rt_files = sorted((live_pkg / 'Runtime').rglob('*.cs'))
    net6_dir = ed / 'NetCoreRuntime/shared/Microsoft.NETCore.App/6.0.21'
    net6_refs = sorted(
        p for p in net6_dir.glob('*.dll')
        if p.name.startswith(('System.', 'Microsoft.', 'netstandard', 'mscorlib'))
        and '.Native.' not in p.name
        and p.name != 'System.Private.CoreLib.dll'
    )
    net6_refs.insert(0, net6_dir / 'System.Private.CoreLib.dll')
    shim_cs = work / 'UnityEngineShim.cs'
    shim_cs.write_text(mrt.UNITY_SHIM_CS, encoding='utf8')
    rc, out, shim_dll = csc_matrix._run_csc(ed, work, 'UnityEngineShim', [shim_cs], net6_refs, [])
    if rc != 0:
        raise AssertionError(f'UnityEngineShim compile failed:\n{out}')
    ext_cs = work / 'ExtGame.cs'
    ext_cs.write_text(EXT_ASM_CS, encoding='utf8')
    rc2, out2, ext_dll = csc_matrix._run_csc(ed, work, 'ExtGameAsm', [ext_cs], net6_refs, [])
    if rc2 != 0:
        raise AssertionError(f'ExtGameAsm compile failed:\n{out2}')
    return ed, dotnet, rt_files, [*net6_refs, shim_dll], shim_dll, ext_dll


def _build_variant(ed: Path, work: Path, tag: str, rt_files, base_refs, shim_dll: Path, ext_dll: Path, defines: list[str]):
    vdir = work / f'var-{tag}'
    vdir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(shim_dll, vdir / shim_dll.name)
    shutil.copy2(ext_dll, vdir / ext_dll.name)
    rc_r, out_r, rt_dll = csc_matrix._run_csc(ed, vdir, 'XZLua.Runtime', rt_files, base_refs, defines)
    if rc_r != 0:
        raise AssertionError(f'{tag} Runtime compile failed:\n{out_r}')
    drv_cs = vdir / f'Rev27_{tag}.cs'
    drv_cs.write_text(DRIVER_CS, encoding='utf8')
    rc_d, out_d, drv_dll = csc_matrix._run_csc(
        ed, vdir, f'Rev27_{tag}', [drv_cs],
        [*base_refs, ext_dll, rt_dll], defines, target='exe',
    )
    if rc_d != 0:
        raise AssertionError(f'{tag} Driver compile failed:\n{out_d}')
    (vdir / f'Rev27_{tag}.runtimeconfig.json').write_text(json.dumps({
        'runtimeOptions': {
            'tfm': 'net6.0',
            'framework': {'name': 'Microsoft.NETCore.App', 'version': '6.0.21'},
        }
    }, indent=2) + '\n', encoding='utf8')
    return vdir, drv_dll


def _run_variant(dotnet: Path, vdir: Path, drv_dll: Path, dll_path: Path, mode: str, fast: bool = True):
    shutil.copy2(dll_path, vdir / 'xlua.dll')
    proc = subprocess.run(
        [str(dotnet), str(drv_dll), mode, '1' if fast else '0'],
        cwd=vdir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf8',
        errors='replace',
        timeout=90,
    )
    if proc.returncode != 0 or 'PASS_COUNT=' not in proc.stdout:
        raise AssertionError(
            f'Rev27Driver failed (var={vdir.name}, mode={mode}, fast={fast}, eng={dll_path.parent.name}, rc={proc.returncode}):\n'
            f'{proc.stdout}'
        )
    return proc.stdout


def _extract_public_methods_with_stack_ops(cs_text: str):
    """Parse C# source to find public methods calling lua_gettop / load_error_func / pcall_prepare + push ops."""
    findings = []
    # Match public method / property-accessor declarations
    sig_re = re.compile(
        r'^\s*public\s+(?!class\b|partial\b|struct\b|enum\b|delegate\b|interface\b|const\b|event\b)'
        r'[^\n;{}]*\([^)]*\)\s*(?:where\s+[^{]+)?\s*\{',
        re.MULTILINE,
    )
    push_ops = ('lua_getref(', 'PushByType(', 'PushAny(', 'push(', 'lua_newtable(', 'xlua_getloaders(')
    start_ops = ('lua_gettop(', 'load_error_func(', 'pcall_prepare(')
    for m in sig_re.finditer(cs_text):
        start = m.end() - 1
        depth = 0
        pos = start
        n = len(cs_text)
        while pos < n:
            ch = cs_text[pos]
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    break
            pos += 1
        body = cs_text[start:pos + 1]
        if any(s in body for s in start_ops) and any(p in body for p in push_ops):
            guarded = (
                'finally' in body
                or 'TableFrame(' in body
                or 'InvokeSessionEnd' in body
                or 'EndSessionSilent' in body
                or 'Monitor.Exit' in body
            )
            if not guarded:
                header = ' '.join(m.group(0).strip().split())
                findings.append(header)
    return findings


class RuntimeReview27RegressionTests(unittest.TestCase):
    def test_static_csharp_to_lua_stack_guard_lint(self):
        """Architectural gate: every public C#->Lua entry point pushing onto Lua stack must restore via finally/TableFrame."""
        with scratch() as td:
            work = Path(td) / 'rev27-stack-lint'
            shutil.copytree(ROOT / 'vendor/Tencent-xLua/Assets/XLua/Src', work / 'Assets/XLua/Src')
            patchset.replay(work, True)
            src_root = work / 'Assets/XLua/Src'
            checked_files = (
                'LuaTable.cs',
                'LuaFunction.cs',
                'LuaEnv.cs',
                'GenericDelegateBridge.cs',
                'DelegateBridge.cs',
            )
            violations = []
            for rel in checked_files:
                text = (src_root / rel).read_text('utf8', errors='replace')
                for header in _extract_public_methods_with_stack_ops(text):
                    violations.append(f'{rel}: {header}')
            self.assertEqual(violations, [], f'Unguarded C#->Lua stack entry points found: {violations}')

            # Also verify generated bridge templates guard stack restoration in finally blocks
            # AND never reference internal LuaEnv members (templates compile in Assembly-CSharp!).
            for tpl in ('Editor/Template/LuaDelegateBridge.tpl.txt', 'Editor/Template/LuaInterfaceBridge.tpl.txt'):
                txt = (src_root / tpl).read_text('utf8', errors='replace')
                self.assertIn('finally', txt, f'{tpl} missing finally stack restoration guard')
                self.assertIn('LuaAPI.lua_settop(L,', txt, f'{tpl} missing lua_settop restoration')
                self.assertIn('_rawL', txt, f'{tpl} must use protected _rawL across Assembly-CSharp boundary')
                for forbidden in ('luaEnv.rawL', 'luaEnv.luaEnvLock', 'luaEnv.translator', 'luaEnv.errorFuncRef'):
                    self.assertNotIn(
                        forbidden, txt,
                        f'{tpl} references internal {forbidden} which fails cross-assembly in Assembly-CSharp!',
                    )

    def test_all_27_regressions_across_engines_and_macro_variants(self):
        """Verify T01-T27 across D+/E1/E2 x FastPath ON/OFF plus non-THREAD_SAFE, UNITY_EDITOR CodeEmit, NATIVE_LUA_PUSHSTRING, and HOTFIX_ENABLE."""
        with scratch() as td:
            work = Path(td)
            env_info = _setup_dotnet_env(work)
            if env_info is None:
                self.skipTest('Unity 2022.3 NetCoreRuntime not installed on this host')
            ed, dotnet, rt_files, base_refs, shim_dll, ext_dll = env_info
            dlls = funplus_upm.resolve_win64_dlls()
            base_defs = ['UNITY_2022_3_OR_NEWER', 'UNITY_STANDALONE_WIN', 'UNITY_64',
                         'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1']

            # 1. Default 3-engine x FastPath ON/OFF matrix (T01-T07, T09-T18, T22-T25, T27-boxed)
            ts_dir, ts_drv = _build_variant(ed, work, 'ts', rt_files, base_refs, shim_dll, ext_dll, [*base_defs, 'THREAD_SAFE'])
            for tag in ('bridge', 'aot', 'jit'):
                for fast in (True, False):
                    out = _run_variant(dotnet, ts_dir, ts_drv, dlls[tag], 'default', fast=fast)
                    self.assertIn('PASS_COUNT=22', out)

            # 2. Non-THREAD_SAFE / non-HOTFIX_ENABLE (T08)
            nots_dir, nots_drv = _build_variant(ed, work, 'nots', rt_files, base_refs, shim_dll, ext_dll, base_defs)
            for tag in ('bridge', 'aot', 'jit'):
                out = _run_variant(dotnet, nots_dir, nots_drv, dlls[tag], 'nothreadsafe', fast=True)
                self.assertIn('PASS_COUNT=1', out)

            # 3. UNITY_EDITOR non-Gen CodeEmit (T19 + T20)
            ed_defs = ['UNITY_2022_3_OR_NEWER', 'UNITY_STANDALONE_WIN', 'UNITY_64',
                       'NET_STANDARD', 'NET_STANDARD_2_1', 'UNITY_EDITOR', 'THREAD_SAFE']
            ed_dir, ed_drv = _build_variant(ed, work, 'editor', rt_files, base_refs, shim_dll, ext_dll, ed_defs)
            out_ed = _run_variant(dotnet, ed_dir, ed_drv, dlls['aot'], 'editor_codeemit', fast=True)
            self.assertIn('PASS_COUNT=1', out_ed)

            # 4. NATIVE_LUA_PUSHSTRING (T21)
            ps_dir, ps_drv = _build_variant(ed, work, 'pushstr', rt_files, base_refs, shim_dll, ext_dll,
                                            [*base_defs, 'THREAD_SAFE', 'NATIVE_LUA_PUSHSTRING'])
            out_ps = _run_variant(dotnet, ps_dir, ps_drv, dlls['aot'], 'native_pushstring', fast=True)
            self.assertIn('PASS_COUNT=1', out_ps)

            # 5. HOTFIX_ENABLE (T26)
            hf_dir, hf_drv = _build_variant(ed, work, 'hotfix', rt_files, base_refs, shim_dll, ext_dll,
                                            [*base_defs, 'HOTFIX_ENABLE'])
            out_hf = _run_variant(dotnet, hf_dir, hf_drv, dlls['aot'], 'hotfix', fast=True)
            self.assertIn('PASS_COUNT=1', out_hf)

    def test_t27_readme_documents_inline_vector_mutator_limits(self):
        """Verify README documents in-place mutator method semantics under optional XZLUA_INLINE_VECTORS."""
        readme = (ROOT / 'README.md').read_text('utf8')
        self.assertIn('XZLUA_INLINE_VECTORS', readme)
        self.assertIn('v:Set', readme)
        self.assertIn('v:Normalize', readme)


if __name__ == '__main__':
    unittest.main()
