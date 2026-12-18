"""Regression suite covering ALL 23 Round-4 core-runtime audit findings (U01-U23),
actionable static leads (64-bit enum, [Optional] string, Generator.cs Item, WSA delegate),
and the architectural handle-liveness & template cross-assembly static lint gate:
  1. Static architecture lint gate:
     - LuaBase._L checks `disposed` before returning luaEnv.L; Equals/GetHashCode guard disposed
     - LuaTable / LuaFunction / GenericDelegateBridge never bypass _L with raw luaEnv.L
     - LuaDelegateBridge.tpl.txt & LuaInterfaceBridge.tpl.txt check _L BEFORE VmCalls shortcuts
       and guard event add/remove with try/finally + _rawL
     - Editor/Generator.cs identifies indexers via GetIndexParameters().Length (not Name == "Item")
     - ObjectTranslator.cs WSA branch binds `o` (not `bridge`)
  2. Default 3-engine (D+/E1/E2) x EnableNativeFastPath ON & OFF:
     U01, U02, U03, U04, U05, U06, U07, U08, U09, U10, U11, U12, U13, U14, U15, U16, U17,
     U19, U21, U22, U23, plus 64-bit Enum and [Optional] string.
  3. UNITY_EDITOR non-Gen CodeEmit variant (E1): U18 (out vs [In,Out] ref in both declaration orders).
  4. XZLUA_INLINE_VECTORS opt-in variant (E1 & E2): U20 (direct field & indexer writes after metatable rawset).
"""
import json
from pathlib import Path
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
from workdirs import scratch


DRIVER_CS = r'''
using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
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
        protected override void Initialize(LuaEnv env, ObjectTranslator translator)
        {
            // Simulate generated XZLuaValues.Install registering a built-in struct codec during LuaEnv startup.
            translator.RegisterPushAndGetAndUpdate<Rev23.BuiltinInitVec>(
                (IntPtr L, Rev23.BuiltinInitVec v) => LuaAPI.lua_pushnumber(L, v.X),
                (IntPtr L, int idx, out Rev23.BuiltinInitVec v) => { v = new Rev23.BuiltinInitVec { X = (float)LuaAPI.lua_tonumber(L, idx) }; },
                (IntPtr L, int idx, Rev23.BuiltinInitVec v) => { }
            );
        }
        protected override DelegateBridge NewBridge(int reference, LuaEnv env) => new DelegateBridge(reference, env);
        protected override void Find(ref Lookup q)
        {
            if (q.Kind == Operation.Static && q.Owner == typeof(Rev23.U09Factories) &&
                q.A == null && q.Result == typeof(Rev23.U09Foo))
            {
                q.Factory = Function<Rev23.U09Foo>;
                q.Found = true;
                return;
            }
            if (q.Kind == Operation.Constructor && q.Owner == typeof(Rev23.U10Struct) &&
                q.A == typeof(int) && q.B == typeof(int) && q.C == typeof(int))
            {
                q.Constructor = Create<int, int, int, Rev23.U10Struct>(q.Translator, (x, y, z) => new Rev23.U10Struct(x, y, z));
                q.Found = true;
                return;
            }
        }
    }
}
#endif

namespace Rev23
{
    // U02
    public static class U02Math
    {
        public static string F(ulong x) => x.ToString();
        public static string F(object x) => "object";
        public static string OnlyU64(ulong x) => x.ToString();
    }

    // U03
    public class U03TiedBox
    {
        public int a;
        public double b;
        public int this[short k] { get => a; set => a = value; }
        public double this[byte k] { get => b; set => b = value; }
    }

    public class U03TiedStringBox
    {
        public int a;
        public string b = "init";
        public int this[short k] { get => a; set => a = value; }
        public string this[byte k] { get => b; set => b = value; }
    }

    // U04
    public class U04ReadOnlyBox
    {
        public int b;
        public int this[int k] => 0;
        public int this[double k] { get => b; set => b = value; }
    }

    // U05
    public enum U05Mode { None = 0, Alpha = 1 }

    // U06
    public struct U06Token
    {
        public int Value;
        public U06Token(int v) => Value = v;
    }

    // U07
    public class U07FailA { public int X = 1; }
    public class U07NextB { public int Y = 2; }

    // U08
    public static class U08Holder
    {
        public static decimal[] Arr;
    }

    public struct BuiltinInitVec { public float X; }

    // U09
    public class U09Foo { public int Id = 9; }
    public static class U09Factories
    {
        static readonly U09Foo Shared = new U09Foo();
        public static U09Foo A() => Shared;
        public static U09Foo B() => Shared;
    }

    // U10
    public struct U10Struct
    {
        public int Tag;
        public U10Struct(in int x, int y, int z) { Tag = 1; }
        public U10Struct(int x, int y, int z) { Tag = 2; }
    }

    // U14
    public class U14Publisher
    {
        private Action<string> h;
        public int ListenerCount => h == null ? 0 : h.GetInvocationList().Length;
        public event Action<string> Ready
        {
            add
            {
                value("go");
                h += value;
            }
            remove
            {
                h -= value;
            }
        }
    }

    // U15
    public class U15Publisher
    {
        private Action handlers;
        private Action last;
        public int RemoveCalls;
        public int FireCalls;
        private bool threwOnce;

        public event Action Ping
        {
            add
            {
                handlers += value;
                last = value;
            }
            remove
            {
                ++RemoveCalls;
                handlers -= value;
                last = null;
                if (!threwOnce)
                {
                    threwOnce = true;
                    throw new InvalidOperationException("first remove throws after detaching one");
                }
            }
        }

        public void Fire()
        {
            handlers?.Invoke();
        }

        public int ListenerCount => handlers == null ? 0 : handlers.GetInvocationList().Length;
    }

    // U16
    public class U16Base
    {
        public int Pick() => 1;
    }

    public class U16Derived : U16Base
    {
        private int Pick(int n) => n;
    }

    // U17
    public static class U17Params
    {
        public static string F(params object[] xs) => "object";
        public static string F(params string[] xs) => "string";

        public static string G(params string[] xs) => "string";
        public static string G(params object[] xs) => "object";

        public static string[] MakeStrings() => new[] { "a", "b" };
    }

#if UNITY_EDITOR
    // U18
    [CSharpCallLua]
    public delegate void U18OutFirst(out int x);
    [CSharpCallLua]
    public delegate void U18InOutSecond([In, Out] ref int x);

    [CSharpCallLua]
    public delegate void U18InOutFirst([In, Out] ref int x);
    [CSharpCallLua]
    public delegate void U18OutSecond(out int x);
#endif

    // U21
    public static class U21Generic
    {
        public static string F<T>() => "zero";
        public static string F<T>(T x) => "one:" + x;
    }

    // U22
    public class U22Sample { public int N = 1; }

    // Static leads: 64-bit Enum & [Optional] string
    [Flags]
    public enum BigFlags64 : ulong
    {
        None = 0,
        High = 1UL << 40,
    }

    public static class OptionalRefLab
    {
        public static string Check([Optional] string s) => s == null ? "NULL" : ("VAL:" + s);
    }

    public static class Program
    {
        static void Assert(bool cond, string msg)
        {
            if (!cond) throw new Exception("ASSERT FAILED: " + msg);
        }

        static IntPtr GetL(LuaEnv env) =>
            (IntPtr)typeof(LuaEnv).GetProperty("L", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public).GetValue(env);

        static ObjectTranslator GetTr(LuaEnv env) =>
            (ObjectTranslator)typeof(LuaEnv).GetField("translator", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public).GetValue(env);

        public static int Main(string[] args)
        {
            GC.KeepAlive(typeof(System.MonoType));
            string mode = args.Length > 0 ? args[0] : "default";
            bool fast = args.Length <= 1 || args[1] != "0";
            XZRuntimeOptions.EnableNativeFastPath = fast;
            var results = new Dictionary<string, string>();

            if (mode == "default")
            {
                RunU01(results);
                RunU02(results);
                RunU03(results);
                RunU04(results);
                RunU05(results);
                RunU06(results);
                RunU07(results);
                RunU08(results);
                RunU09(results);
                RunU10(results);
                RunU11(results);
                RunU12(results);
                RunU13(results);
                RunU14(results);
                RunU15(results);
                RunU16(results);
                RunU17(results);
                RunU19(results);
                RunU21(results);
                RunU22(results);
                RunU23(results);
                RunStaticLeads(results);
            }
#if UNITY_EDITOR
            else if (mode == "editor_u18")
            {
                RunU18(results);
            }
#endif
#if XZLUA_INLINE_VECTORS
            else if (mode == "inline_u20")
            {
                RunU20(results);
            }
#endif
            Console.WriteLine("PASS_COUNT=" + results.Count);
            return 0;
        }

        static void RunU01(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var L = GetL(env);
                // Disposed LuaFunction must NOT invoke newly allocated function reusing its ref slot
                var oldFn = env.LoadString("return 1");
                oldFn.Dispose();
                var curFn = env.LoadString("marker = 42; return 2");
                int topBefore = LuaAPI.lua_gettop(L);
                bool threwCall = false;
                try { oldFn.Call(); } catch (ObjectDisposedException) { threwCall = true; }
                Assert(threwCall, "U01 oldFn.Call did not throw ObjectDisposedException");
                Assert(LuaAPI.lua_gettop(L) == topBefore, "U01 oldFn.Call leaked Lua stack");
                Assert(env.Global.Get<object>("marker") == null, "U01 oldFn.Call had side effect on curFn");
                bool threwFunc = false;
                try { oldFn.Func<int, int>(1); } catch (ObjectDisposedException) { threwFunc = true; }
                Assert(threwFunc, "U01 oldFn.Func did not throw ObjectDisposedException");
                Assert(!oldFn.Equals(curFn), "U01 disposed LuaFunction.Equals returned true for reused slot");
                Assert(Convert.ToInt32(curFn.Call()[0]) == 2, "U01 curFn should still return 2");
                curFn.Dispose();

                // Disposed LuaTable must NOT read/write newly allocated table reusing its ref slot
                var oldTbl = env.NewTable();
                oldTbl.Dispose();
                var curTbl = env.NewTable();
                curTbl.Set("x", 5);
                topBefore = LuaAPI.lua_gettop(L);
                bool threwGet = false;
                try { oldTbl.Get<string, int>("x", out _); } catch (ObjectDisposedException) { threwGet = true; }
                Assert(threwGet, "U01 oldTbl.Get did not throw ObjectDisposedException");
                bool threwSet = false;
                try { oldTbl.Set("x", 44); } catch (ObjectDisposedException) { threwSet = true; }
                Assert(threwSet, "U01 oldTbl.Set did not throw ObjectDisposedException");
                bool threwGetStr = false;
                try { oldTbl.Get<int>("x"); } catch (ObjectDisposedException) { threwGetStr = true; }
                Assert(threwGetStr, "U01 oldTbl.Get<int>(string) did not throw ObjectDisposedException");
                bool threwInPath = false;
                try { oldTbl.GetInPath<int>("x"); } catch (ObjectDisposedException) { threwInPath = true; }
                Assert(threwInPath, "U01 oldTbl.GetInPath did not throw ObjectDisposedException");
                Assert(LuaAPI.lua_gettop(L) == topBefore, "U01 oldTbl calls leaked Lua stack");
                Assert(curTbl.Get<int>("x") == 5, "U01 oldTbl corrupted curTbl");
                Assert(!oldTbl.Equals(curTbl), "U01 disposed LuaTable.Equals returned true for reused slot");
                curTbl.Dispose();
            }
            res["U01"] = "ok";
        }

        static void RunU02(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    local M = CS.Rev23.U02Math
                    local a = M.F(2.0^62)
                    local b = M.F(2.0^63)
                    local c = M.F(2.0^64)
                    local d = M.OnlyU64(uint64.parse('18446744073709551615'))
                    local e = M.OnlyU64(2.0^63)
                    local f = M.F(-1)
                    return a, b, c, d, e, f
                ");
                Assert((string)r[0] == "4611686018427387904", "U02 2^62 got " + r[0]);
                Assert((string)r[1] == "9223372036854775808", "U02 2^63 got " + r[1]);
                Assert((string)r[2] == "object", "U02 2^64 got " + r[2]);
                Assert((string)r[3] == "18446744073709551615", "U02 uint64 max got " + r[3]);
                Assert((string)r[4] == "9223372036854775808", "U02 OnlyU64(2^63) got " + r[4]);
                Assert((string)r[5] == "object", "U02 F(-1) got " + r[5]);
            }
            res["U02"] = "ok";
        }

        static void RunU03(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var box = new U03TiedBox();
                var sbox = new U03TiedStringBox();
                env.Global.Set("box", box);
                env.Global.Set("sbox", sbox);
                var r = env.DoString(@"
                    box[1] = 7
                    local v1, a1, b1 = box[1], box.a, box.b
                    box[1] = 7.5
                    local v2, a2, b2 = box[1], box.a, box.b
                    box[1] = 9.0
                    local v3, a3, b3 = box[1], box.a, box.b
                    local okStr = pcall(function() sbox[1] = 'nope' end)
                    return v1, a1, b1, v2, a2, b2, v3, a3, b3, okStr, sbox.b
                ");
                Assert(Convert.ToInt32(r[0]) == 7 && Convert.ToInt32(r[1]) == 7 && Convert.ToDouble(r[2]) == 0.0, "U03 step1 failed");
                Assert(Convert.ToInt32(r[3]) == Convert.ToInt32(r[4]) && Convert.ToDouble(r[5]) == 0.0,
                    "U03 step2 diverged: v=" + r[3] + " a=" + r[4] + " b=" + r[5]);
                Assert(Convert.ToInt32(r[6]) == 9 && Convert.ToInt32(r[7]) == 9 && Convert.ToDouble(r[8]) == 0.0, "U03 step3 failed");
                Assert(!(bool)r[9] && (string)r[10] == "init", "U03 string write fell through to byte indexer!");
            }
            res["U03"] = "ok";
        }

        static void RunU04(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var ro = new U04ReadOnlyBox();
                env.Global.Set("ro", ro);
                var r = env.DoString(@"
                    local ok = pcall(function() ro[1] = 7 end)
                    local bAfterRo = ro.b
                    ro[1.5] = 9
                    return ok, bAfterRo, ro[1], ro.b
                ");
                Assert(!(bool)r[0], "U04 write to exact readonly indexer did not error!");
                Assert(Convert.ToInt32(r[1]) == 0, "U04 write to exact readonly indexer modified ro.b = " + r[1]);
                Assert(Convert.ToInt32(r[2]) == 0, "U04 ro[1] expected 0");
                Assert(Convert.ToInt32(r[3]) == 9, "U04 ro[1.5]=9 failed, ro.b=" + r[3]);
            }
            res["U04"] = "ok";
        }

        static void RunU05(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                env.DoString("l = {0}; d = {x = 0}; s = 0");
                var l1 = env.Global.Get<List<U05Mode>>("l");
                var d1 = env.Global.Get<Dictionary<string, U05Mode>>("d");
                var s1 = env.Global.Get<U05Mode>("s");
                Assert(l1.Count == 1 && l1[0] == U05Mode.None && d1["x"] == U05Mode.None && s1 == U05Mode.None, "U05 warmup failed");

                GetTr(env).RegisterCaster<U05Mode>((IntPtr L, int idx, out U05Mode val) => { val = U05Mode.Alpha; });

                var l2 = env.Global.Get<List<U05Mode>>("l");
                var d2 = env.Global.Get<Dictionary<string, U05Mode>>("d");
                var s2 = env.Global.Get<U05Mode>("s");
                Assert(l2.Count == 1 && l2[0] == U05Mode.Alpha, "U05 List<Mode> still used stale caster: " + l2[0]);
                Assert(d2.Count == 1 && d2["x"] == U05Mode.Alpha, "U05 Dictionary<string,Mode> still used stale caster: " + d2["x"]);
                Assert(s2 == U05Mode.Alpha, "U05 single Mode failed");
            }
            res["U05"] = "ok";
        }

        static void RunU06(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                GetTr(env).RegisterCaster<U06Token>((IntPtr L, int idx, out U06Token val) =>
                {
                    if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TSTRING && LuaAPI.lua_tostring(L, idx) == "A")
                    {
                        val = new U06Token(7);
                        return;
                    }
                    throw new InvalidCastException("bad token");
                });
                env.DoString("single = 'A'; arr = {'A'}; dict = {x = 'A'}");
                var single = env.Global.Get<U06Token?>("single");
                var listPlain = env.Global.Get<List<U06Token>>("arr");
                var listNull = env.Global.Get<List<U06Token?>>("arr");
                var dictNull = env.Global.Get<Dictionary<string, U06Token?>>("dict");
                Assert(single.HasValue && single.Value.Value == 7, "U06 single Token? failed");
                Assert(listPlain.Count == 1 && listPlain[0].Value == 7, "U06 List<Token> failed");
                Assert(listNull.Count == 1 && listNull[0].HasValue && listNull[0].Value.Value == 7, "U06 List<Token?> dropped item, count=" + listNull.Count);
                Assert(dictNull.Count == 1 && dictNull["x"].HasValue && dictNull["x"].Value.Value == 7, "U06 Dictionary<string,Token?> dropped item, count=" + dictNull.Count);
            }
            res["U06"] = "ok";
        }

        static void RunU07(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var tr = GetTr(env);
                tr.DelayWrapLoader(typeof(U07FailA), L =>
                {
                    tr.PushDecimal(L, 1m);
                    LuaAPI.lua_pop(L, 1);
                    throw new InvalidOperationException("intentional U07 loader failure");
                });
                bool threw = false;
                try { tr.GetTypeId(GetL(env), typeof(U07FailA)); } catch (InvalidOperationException) { threw = true; }
                Assert(threw, "U07 expected loader throw");

                int idB = tr.GetTypeId(GetL(env), typeof(U07NextB));
                Assert(idB > 0, "U07 GetTypeId(B) failed");
                env.Global.Set("d", 2m);
                env.Global.Set("b", new U07NextB());
                var r = env.DoString("return getmetatable(d) == getmetatable(b), b.Y");
                Assert(!(bool)r[0], "U07 REGRESSION: decimal and U07NextB share metatable!");
                Assert(Convert.ToInt32(r[1]) == 2, "U07 B.Y failed");
            }
            res["U07"] = "ok";
        }

        static void RunU08(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                U08Holder.Arr = new decimal[] { 1m, 0m };
                GetTr(env).RegisterCaster<decimal>((IntPtr L, int idx, out decimal val) => { val = 42m; });
                env.Global.Set("a", U08Holder.Arr);
                env.DoString("a[1] = 1");
                Assert(U08Holder.Arr[1] == 42m, "U08 literal assign expected 42m, got " + U08Holder.Arr[1]);
                U08Holder.Arr[1] = 0m;
                env.DoString("a[1] = a[0]");
                Assert(U08Holder.Arr[1] == 42m, "U08 userdata assign bypassed RegisterCaster<decimal>, got " + U08Holder.Arr[1]);
            }
            res["U08"] = "ok";
        }

        static void RunU09(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var tr = GetTr(env);
                var usesDefault = typeof(ObjectTranslator).GetMethod("UsesDefaultCodec", BindingFlags.Instance | BindingFlags.NonPublic);
                Assert((bool)usesDefault.Invoke(tr, new object[] { typeof(BuiltinInitVec) }),
                    "BuiltinInitVec registered during Initialize must NOT poison UsesDefaultCodec!");
                Assert((bool)usesDefault.Invoke(tr, new object[] { typeof(int) }),
                    "int UsesDefaultCodec must remain true after built-in Initialize codecs!");

                var before = env.DoString("return type(CS.Rev23.U09Factories.A())");
                Assert((string)before[0] == "userdata", "U09 warmup expected userdata");

                tr.RegisterPushAndGetAndUpdate<U09Foo>(
                    (IntPtr L, U09Foo v) => LuaAPI.lua_pushstring(L, "custom_foo"),
                    (IntPtr L, int idx, out U09Foo v) => { v = new U09Foo(); },
                    (IntPtr L, int idx, U09Foo v) => { }
                );
                Assert(!(bool)usesDefault.Invoke(tr, new object[] { typeof(U09Foo) }),
                    "User-registered U09Foo must mark UsesDefaultCodec false!");

                var after = env.DoString("return type(CS.Rev23.U09Factories.A()), CS.Rev23.U09Factories.A(), type(CS.Rev23.U09Factories.B()), CS.Rev23.U09Factories.B()");
                Assert((string)after[0] == "string" && (string)after[1] == "custom_foo", "U09 pre-bound A() returned " + after[0]);
                Assert((string)after[2] == "string" && (string)after[3] == "custom_foo", "U09 post-bound B() returned " + after[2]);
            }
            res["U09"] = "ok";
        }

        static void RunU10(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString("return CS.Rev23.U10Struct(1, 2, 3).Tag");
                Assert(Convert.ToInt32(r[0]) == 1, "U10 generated signature hijacked `in int` constructor, got Tag=" + r[0]);
            }
            res["U10"] = "ok";
        }

        static void RunU11(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                using (var t = env.NewTable())
                {
                    var p1 = new IntPtr(1);
                    var p2 = new IntPtr(2);
                    t.Set(p1, 42);
                    t.Set(p2, 43);
                    var seen = new Dictionary<IntPtr, int>();
                    t.ForEach<object, int>((k, v) =>
                    {
                        Assert(k is IntPtr, "U11 key was not IntPtr: " + (k == null ? "null" : k.GetType().Name));
                        seen[(IntPtr)k] = v;
                    });
                    Assert(seen.Count == 2 && seen[p1] == 42 && seen[p2] == 43, "U11 IntPtr keys missing/wrong");
                    Assert(t.Get<IntPtr, int>(p1) == 42 && t.Get<IntPtr, int>(p2) == 43, "U11 readback by IntPtr failed");
                }
            }
            res["U11"] = "ok";
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void BuildAlternatingChain(LuaEnv env, int depth)
        {
            object cur = env.Global.Get<Action<string>>("cb");
            for (int i = 0; i < depth; ++i)
            {
                var tbl = env.NewTable();
                tbl.Set("payload", new object[] { cur });
                cur = tbl;
            }
            cur = null;
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void HoldAndRejectDispose(LuaEnv env2)
        {
            var held = env2.Global.Get<Action<string>>("cb");
            bool threw = false;
            try { env2.Dispose(); } catch (InvalidOperationException) { threw = true; }
            Assert(threw, "U12 control: Dispose should reject externally held delegate");
            GC.KeepAlive(held);
        }

        static void RunU12(Dictionary<string, string> res)
        {
            // 5-layer alternating C#<->Lua cycle must converge on FIRST Dispose
            var env = new LuaEnv();
            env.DoString("function cb(x) return x end");
            BuildAlternatingChain(env, 5);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            try { env.Dispose(); }
            catch (Exception ex) { throw new Exception("U12 5-layer FIRST Dispose failed: " + ex.Message, ex); }

            // Control: externally held delegate must still reject Dispose
            var env2 = new LuaEnv();
            env2.DoString("function cb(x) return x end");
            HoldAndRejectDispose(env2);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            env2.Dispose();

            res["U12"] = "ok";
        }

        static void RunU13(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                env.DoString("save_pcall = pcall; save_error = error; pcall = nil; error = nil");
                env.FullGc();
                env.GcStep(1);
                // Even with global pcall/error nilled, __gc finalizer error must propagate cleanly and restore stack
                int topBefore = LuaAPI.lua_gettop(GetL(env));
                env.DoString("setmetatable({}, { __gc = function() save_error('u13_boom') end })");
                bool threw = false;
                try { env.FullGc(); } catch (LuaException ex) { threw = ex.Message.Contains("u13_boom"); }
                Assert(threw, "U13 __gc error did not propagate");
                Assert(LuaAPI.lua_gettop(GetL(env)) == topBefore, "U13 stack leaked after __gc error");
            }
            res["U13"] = "ok";
        }

        static void RunU14(Dictionary<string, string> res)
        {
            var pub = new U14Publisher();
            var env = new LuaEnv();
            env.Global.Set("p", pub);
            env.DoString(@"
                local f
                f = function(i) p:Ready('-', f) end
                p:Ready('+', f)
            ");
            Assert(pub.ListenerCount == 1, "U14 expected 1 listener after notify-then-attach");
            env.DetachEvents();
            Assert(pub.ListenerCount == 0, "U14 DetachEvents left " + pub.ListenerCount + " listener(s)!");
            env.Dispose();
            res["U14"] = "ok";
        }

        static void RunU15(Dictionary<string, string> res)
        {
            var pub = new U15Publisher();
            var env = new LuaEnv();
            env.Global.Set("p", pub);
            env.DoString(@"
                fired = 0
                local function f() fired = fired + 1 end
                p:Ping('+', f)
                p:Ping('+', f)
            ");
            Assert(pub.ListenerCount == 2, "U15 expected 2 listeners");
            env.DetachEvents();
            env.DetachEvents();
            Assert(pub.RemoveCalls == 2, "U15 expected exact 2 remove calls, got " + pub.RemoveCalls);
            Assert(pub.ListenerCount == 0, "U15 left " + pub.ListenerCount + " listener(s)");
            pub.Fire();
            Assert(env.Global.Get<int>("fired") == 0, "U15 detached listener still fired");
            env.Dispose();
            res["U15"] = "ok";
        }

        static void RunU16(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                env.Global.Set("d", new U16Derived());
                var r1 = env.DoString("return d:Pick()");
                Assert(Convert.ToInt32(r1[0]) == 1, "U16 before private_accessible failed");
                var r2 = env.DoString(@"
                    xlua.private_accessible(CS.Rev23.U16Derived)
                    return d:Pick(), d:Pick(2)
                ");
                Assert(Convert.ToInt32(r2[0]) == 1, "U16 inherited public Pick() hidden after private_accessible");
                Assert(Convert.ToInt32(r2[1]) == 2, "U16 private Pick(2) failed");
            }
            res["U16"] = "ok";
        }

        static void RunU17(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    local arr = CS.Rev23.U17Params.MakeStrings()
                    return CS.Rev23.U17Params.F(arr), CS.Rev23.U17Params.G(arr)
                ");
                Assert((string)r[0] == "string", "U17 F(string[]) returned " + r[0]);
                Assert((string)r[1] == "string", "U17 G(string[]) returned " + r[1]);
            }
            res["U17"] = "ok";
        }

#if UNITY_EDITOR
        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunU18Body(LuaEnv env)
        {
            env.DoString("function f(x) return (x or 0) + 1 end");
            var a1 = env.Global.Get<U18OutFirst>("f");
            var b1 = env.Global.Get<U18InOutSecond>("f");
            a1(out int oa);
            int rb = 7;
            b1(ref rb);
            Assert(oa == 1, "U18 order1 out expected 1, got " + oa);
            Assert(rb == 8, "U18 order1 [In,Out] ref expected 8, got " + rb);

            var b2 = env.Global.Get<U18InOutFirst>("f");
            var a2 = env.Global.Get<U18OutSecond>("f");
            int rb2 = 7;
            b2(ref rb2);
            a2(out int oa2);
            Assert(rb2 == 8, "U18 order2 [In,Out] ref expected 8, got " + rb2);
            Assert(oa2 == 1, "U18 order2 out expected 1, got " + oa2);
        }

        static void RunU18(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                RunU18Body(env);
                GC.Collect();
                GC.WaitForPendingFinalizers();
            }
            res["U18"] = "ok";
        }
#endif

        static void RunU19(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var L = GetL(env);
                int top = LuaAPI.lua_gettop(L);
                try
                {
                    LuaAPI.lua_pushstring(L, "Cat");
                    Assert(LuaAPI.xlua_is_eq_str(L, -1, "Cat"), "U19 ASCII Cat failed");
                    Assert(!LuaAPI.xlua_is_eq_str(L, -1, "Dog"), "U19 ASCII mismatch failed");
                    LuaAPI.lua_pop(L, 1);

                    LuaAPI.lua_pushstring(L, "\u732B"); // 猫
                    Assert(LuaAPI.xlua_is_eq_str(L, -1, "\u732B"), "U19 non-ASCII CJK eq failed");
                    Assert(!LuaAPI.xlua_is_eq_str(L, -1, "\u72D7"), "U19 non-ASCII CJK neq failed");
                }
                finally
                {
                    LuaAPI.lua_settop(L, top);
                }
            }
            res["U19"] = "ok";
        }

#if XZLUA_INLINE_VECTORS
        static void RunU20(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    local v = CS.UnityEngine.Vector3(1, 2, 3)
                    v.x = 4
                    assert(v.x == 4)
                    rawset(debug.getmetatable(v), 'extra', true)
                    v.x = 5
                    local function setY(n) v.y = n end
                    setY(6)
                    v[2] = 7
                    return v.x, v.y, v.z
                ");
                Assert(Convert.ToDouble(r[0]) == 5.0, "U20 v.x after rawset expected 5, got " + r[0]);
                Assert(Convert.ToDouble(r[1]) == 6.0, "U20 upvalue v.y after rawset expected 6, got " + r[1]);
                Assert(Convert.ToDouble(r[2]) == 7.0, "U20 v[2] after rawset expected 7, got " + r[2]);
            }
            res["U20"] = "ok";
        }
#endif

        static void RunU21(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    local m0 = xlua.get_generic_method(CS.Rev23.U21Generic, 'F')(CS.System.Int32)
                    local m1 = xlua.get_generic_method(CS.Rev23.U21Generic, 'F', 1)(CS.System.Int32)
                    local m1f = xlua.get_generic_method(CS.Rev23.U21Generic, 'F', 1.0)(CS.System.Int32)
                    local okFrac = pcall(xlua.get_generic_method, CS.Rev23.U21Generic, 'F', 1.5)
                    local okNeg = pcall(xlua.get_generic_method, CS.Rev23.U21Generic, 'F', -1)
                    local okOob = pcall(xlua.get_generic_method, CS.Rev23.U21Generic, 'F', 99)
                    local okStr = pcall(xlua.get_generic_method, CS.Rev23.U21Generic, 'F', 'bad')
                    return m0(), m1(7), m1f(9), okFrac, okNeg, okOob, okStr
                ");
                Assert((string)r[0] == "zero", "U21 default 0 failed");
                Assert((string)r[1] == "one:7", "U21 int 1 failed");
                Assert((string)r[2] == "one:9", "U21 float 1.0 selected wrong overload: " + r[2]);
                Assert(!(bool)r[3] && !(bool)r[4] && !(bool)r[5] && !(bool)r[6], "U21 invalid index did not error");
            }
            res["U21"] = "ok";
        }

        static void RunU22(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                string coreAsm = typeof(string).Assembly.GetName().Name;
                env.Global.Set("coreAsm", coreAsm);
                var r = env.DoString(@"
                    local tname1 = 'System.Collections.Generic.Dictionary`2[System.String,Rev23.U22Sample[,]]'
                    local tname2 = 'System.Collections.Generic.Dictionary`2[[System.String, ' .. coreAsm .. '],Rev23.U22Sample[,]]'
                    local g1 = CS.System.Collections.Generic.List(tname1)
                    local g2 = CS.System.Collections.Generic.List(tname2)
                    return g1 ~= nil, g2 ~= nil, g1 == g2
                ");
                Assert((bool)r[0] && (bool)r[1] && (bool)r[2], "U22 assembly-qualified generic arg failed");
            }
            res["U22"] = "ok";
        }

        static void RunU23(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                env.AddLoader((ref string path) =>
                {
                    if (path == "u23_bom_mod")
                    {
                        byte[] body = Encoding.UTF8.GetBytes("return 42");
                        byte[] withBom = new byte[3 + body.Length];
                        withBom[0] = 0xEF; withBom[1] = 0xBB; withBom[2] = 0xBF;
                        Buffer.BlockCopy(body, 0, withBom, 3, body.Length);
                        return withBom;
                    }
                    return null;
                });
                var r = env.DoString("return require('u23_bom_mod')");
                Assert(Convert.ToInt32(r[0]) == 42, "U23 UTF-8 BOM module failed");
            }
            res["U23"] = "ok";
        }

        static void RunStaticLeads(Dictionary<string, string> res)
        {
            using (var env = new LuaEnv())
            {
                // 64-bit enum numeric conversion preserves bit 40
                env.DoString("bigFlagVal = 1 << 40");
                var fl = env.Global.Get<BigFlags64>("bigFlagVal");
                Assert(fl == BigFlags64.High, "StaticLead 64-bit enum truncated: " + fl);

                // [Optional] string omitted passes null, not Missing.Value
                var r = env.DoString("return CS.Rev23.OptionalRefLab.Check(), CS.Rev23.OptionalRefLab.Check('hi')");
                Assert((string)r[0] == "NULL", "StaticLead [Optional] string omitted got " + r[0]);
                Assert((string)r[1] == "VAL:hi", "StaticLead [Optional] string explicit got " + r[1]);
            }
            res["StaticLeads"] = "ok";
        }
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
    return ed, dotnet, rt_files, [*net6_refs, shim_dll], shim_dll


def _build_variant(ed: Path, work: Path, tag: str, rt_files, base_refs, shim_dll: Path, defines: list[str]):
    vdir = work / f'var-{tag}'
    vdir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(shim_dll, vdir / shim_dll.name)
    rc_r, out_r, rt_dll = csc_matrix._run_csc(ed, vdir, 'XZLua.Runtime', rt_files, base_refs, defines)
    if rc_r != 0:
        raise AssertionError(f'{tag} Runtime compile failed:\n{out_r}')
    drv_cs = vdir / f'Rev23_{tag}.cs'
    drv_cs.write_text(DRIVER_CS, encoding='utf8')
    rc_d, out_d, drv_dll = csc_matrix._run_csc(
        ed, vdir, f'Rev23_{tag}', [drv_cs],
        [*base_refs, rt_dll], defines, target='exe',
    )
    if rc_d != 0:
        raise AssertionError(f'{tag} Driver compile failed:\n{out_d}')
    (vdir / f'Rev23_{tag}.runtimeconfig.json').write_text(json.dumps({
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
            f'Rev23Driver failed (var={vdir.name}, mode={mode}, fast={fast}, eng={dll_path.parent.name}, rc={proc.returncode}):\n'
            f'{proc.stdout}'
        )
    return proc.stdout


class RuntimeReview23RegressionTests(unittest.TestCase):
    def test_static_handle_liveness_and_template_guards(self):
        """Architectural gate: all LuaBase subclasses & templates must guard handle liveness via _L before consuming luaReference."""
        with scratch() as td:
            work = Path(td) / 'rev23-liveness-lint'
            shutil.copytree(ROOT / 'vendor/Tencent-xLua/Assets/XLua/Src', work / 'Assets/XLua/Src')
            patchset.replay(work, True)
            src = work / 'Assets/XLua/Src'

            lb = (src / 'LuaBase.cs').read_text('utf8', errors='replace')
            self.assertIn('if (disposed) throw new ObjectDisposedException', lb)
            self.assertIn('if (disposed || rhs.disposed)', lb)

            for rel in ('LuaTable.cs', 'LuaFunction.cs', 'GenericDelegateBridge.cs'):
                txt = (src / rel).read_text('utf8', errors='replace')
                self.assertNotIn('var L = luaEnv.L;', txt, f'{rel} bypasses LuaBase._L disposal guard!')
                self.assertNotIn('var state = luaEnv.L;', txt, f'{rel} bypasses LuaBase._L disposal guard!')

            dtpl = (src / 'Editor/Template/LuaDelegateBridge.tpl.txt').read_text('utf8', errors='replace')
            self.assertLess(dtpl.index('RealStatePtr L = _L;'), dtpl.index('VmCalls.TryPair'),
                            'LuaDelegateBridge.tpl.txt must check _L BEFORE VmCalls shortcut!')

            itpl = (src / 'Editor/Template/LuaInterfaceBridge.tpl.txt').read_text('utf8', errors='replace')
            self.assertLess(itpl.index('RealStatePtr L = _L;'), itpl.index('VmCalls.Member'),
                            'LuaInterfaceBridge.tpl.txt must check _L BEFORE VmCalls.Member shortcut!')
            self.assertGreaterEqual(itpl.count('if (_rawL != RealStatePtr.Zero)'), 7,
                                    'LuaInterfaceBridge.tpl.txt must guard methods, properties, events & indexers!')

            gen = (src / 'Editor/Generator.cs').read_text('utf8', errors='replace')
            self.assertNotIn('prop.Name == "Item"', gen, 'Generator.cs still detects indexers by Item name!')
            self.assertNotIn('prop.Name != "Item"', gen, 'Generator.cs still filters properties by Item name!')

            ot = (src / 'ObjectTranslator.cs').read_text('utf8', errors='replace')
            self.assertNotIn('methodInfo.CreateDelegate(delegateType, bridge)', ot,
                             'ObjectTranslator.cs WSA delegate factory still captures first bridge!')

    def test_all_23_regressions_and_static_leads_across_engines_and_variants(self):
        """Verify U01-U23 and actionable static leads across D+/E1/E2 x FastPath ON/OFF, UNITY_EDITOR CodeEmit, and XZLUA_INLINE_VECTORS."""
        with scratch() as td:
            work = Path(td)
            env_info = _setup_dotnet_env(work)
            if env_info is None:
                self.skipTest('Unity 2022.3 NetCoreRuntime not installed on this host')
            ed, dotnet, rt_files, base_refs, shim_dll = env_info
            dlls = funplus_upm.resolve_win64_dlls()
            base_defs = ['UNITY_2022_3_OR_NEWER', 'UNITY_STANDALONE_WIN', 'UNITY_64',
                         'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1', 'THREAD_SAFE']

            # 1. Default 3-engine x FastPath ON/OFF (22 items: U01-U17, U19, U21-U23, StaticLeads)
            ts_dir, ts_drv = _build_variant(ed, work, 'default', rt_files, base_refs, shim_dll, base_defs)
            for tag in ('bridge', 'aot', 'jit'):
                for fast in (True, False):
                    out = _run_variant(dotnet, ts_dir, ts_drv, dlls[tag], 'default', fast=fast)
                    self.assertIn('PASS_COUNT=22', out)

            # 2. UNITY_EDITOR non-Gen CodeEmit (U18)
            ed_dir, ed_drv = _build_variant(ed, work, 'editor', rt_files, base_refs, shim_dll, [*base_defs, 'UNITY_EDITOR'])
            out_ed = _run_variant(dotnet, ed_dir, ed_drv, dlls['aot'], 'editor_u18', fast=True)
            self.assertIn('PASS_COUNT=1', out_ed)

            # 3. XZLUA_INLINE_VECTORS opt-in (U20 across E1 & E2)
            inl_dir, inl_drv = _build_variant(ed, work, 'inline', rt_files, base_refs, shim_dll, [*base_defs, 'XZLUA_INLINE_VECTORS'])
            for tag in ('aot', 'jit'):
                out_inl = _run_variant(dotnet, inl_dir, inl_drv, dlls[tag], 'inline_u20', fast=True)
                self.assertIn('PASS_COUNT=1', out_inl)


if __name__ == '__main__':
    unittest.main()
