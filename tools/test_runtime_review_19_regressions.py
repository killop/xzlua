"""Regression suite covering ALL 19 core-runtime code-review issues (R01-R19)
and closing the 3 runtime test-matrix blind spots:
  1. Isolated subprocess deadlock & lock-leak proofs (R01 THREAD_SAFE + HOTFIX_ENABLE, R14).
  2. Default 3-engine (D+/E1/E2) semantic matrix with fast-path ON/OFF (R02, R03, R05-R11, R13, R15, R17, R18).
  3. Non-THREAD_SAFE / non-HOTFIX_ENABLE runtime matrix (R04, R12 GetKeys/GetKeys<T>).
  4. Explicit XZLUA_INLINE_VECTORS matrix on E1 & E2 (R16 setmetatable, R19 int64->double->float rounding + JIT).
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
from workdirs import scratch


DRIVER_CS = r'''
using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Threading;
using System.Threading.Tasks;
using UnityEngine;
using XLua;
using LuaAPI = XLua.LuaDLL.Lua;

namespace Rev19
{
    public enum SampleEnum { Zero = 0, Seven = 7, Nine = 9 }

    public class OrderBase
    {
        public int BaseTag;
    }

    public class OrderDto : OrderBase
    {
        public static int DefaultPrice = 100;
        public readonly int ReadonlyId = 5;
        public int Amount;
    }

    public struct RefBox
    {
        public int X;
        public RefBox(int x) { X = x; }
    }

    public static class OverloadLab
    {
        public static string M(byte x, int y, int z, int w) => "byte:" + x;
        public static string M(float x, float y, float z, float w) => "float:" + x;
        public static string N(byte x) => "byte:" + x;
        public static string N(object x) => "object:" + x;
        public static string OnlyByte(byte x) => "onlybyte:" + x;
    }

    public static class ParamLab
    {
        public static int Pick(in int? x = null) => x ?? 7;
        public static int DoubleIn(in int x) => x * 2;
        public static void ClearRef(ref int? x) { x = null; }
        public static void MutateStruct(ref RefBox b) { b.X += 10; }
    }

    public class OpProbe
    {
        public int Val = 1;
        public int op_reset() => 1;
        public int Ping() => 42;
        public static OpProbe operator +(OpProbe a, OpProbe b) => new OpProbe { Val = a.Val + b.Val };
    }

    public class DelayProbe
    {
        public int Ping() => 99;
    }

    public class CasterProbe
    {
        public static int StaticField;
        public int InstanceField;
    }

    public class HealthyEventHost
    {
        public event Action Ping;
        public int ListenerCount => Ping == null ? 0 : Ping.GetInvocationList().Length;
        public void Fire() => Ping?.Invoke();
    }

    public class ThrowBeforeRemoveHost
    {
        private Action listeners;
        public int RemoveCalls;
        public int ListenerCount => listeners == null ? 0 : listeners.GetInvocationList().Length;
        public event Action E
        {
            add { listeners += value; }
            remove
            {
                ++RemoveCalls;
                if (RemoveCalls == 1) throw new InvalidOperationException("busy");
                listeners -= value;
            }
        }
    }

    public class ThrowAfterRemoveHost
    {
        private Action listeners;
        public int RemoveCalls;
        public int ListenerCount => listeners == null ? 0 : listeners.GetInvocationList().Length;
        public event Action E
        {
            add { listeners += value; }
            remove
            {
                ++RemoveCalls;
                listeners -= value;
                if (RemoveCalls == 1) throw new InvalidOperationException("after-remove");
            }
        }
    }

    public class OpaqueRemoveHost
    {
        private readonly List<object> opaque = new List<object>();
        public int RemoveCalls;
        public int ListenerCount => opaque.Count;
        public event Action E
        {
            add { opaque.Add(value); }
            remove
            {
                ++RemoveCalls;
                if (opaque.Count > 0) throw new InvalidOperationException("opaque-fail");
            }
        }
        public void ClearManual() => opaque.Clear();
    }

    public static class Program
    {
        static void Require(bool cond, string msg)
        {
            if (!cond) throw new Exception("REV19_FAIL: " + msg);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void DropTempTable(LuaEnv a)
        {
            var t = a.NewTable();
            t.Set("k", 123);
        }

        static IntPtr GetRawL(LuaEnv env)
        {
            var f = typeof(LuaEnv).GetField("rawL", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
            return (IntPtr)f.GetValue(env);
        }

        static ObjectTranslator GetTranslator(LuaEnv env)
        {
            var f = typeof(LuaEnv).GetField("translator", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
            return (ObjectTranslator)f.GetValue(env);
        }

        static int RunR01(bool paramlessDispose)
        {
            var a = new LuaEnv();
            var b = new LuaEnv();
            try
            {
                a.Global.Set("closeB", (Action)(() =>
                {
                    DropTempTable(a);
                    if (paramlessDispose) b.Dispose();
                    else b.Dispose(true);
                }));
                a.DoString("closeB()");
                a.Tick();
            }
            finally
            {
                a.Dispose();
            }
            Console.WriteLine("R01_OK|paramless=" + paramlessDispose);
            return 0;
        }

#if HOTFIX_ENABLE
        static int RunR14(string branch)
        {
            var env = new LuaEnv();
            env.DoString("function noop(x) return x + 1 end");
            var flags = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;
            IntPtr rawL = (IntPtr)typeof(LuaEnv).GetField("rawL", flags).GetValue(env);
            object envLock = typeof(LuaEnv).GetProperty("luaEnvLock", flags).GetValue(env);
            int regIdx = LuaAPI.xlua_get_registry_index();
            LuaAPI.xlua_getglobal(rawL, "noop");
            int fnRef = LuaAPI.luaL_ref(rawL, regIdx);
            var bridge = new DelegateBridge(fnRef, env);

            bridge.InvokeSessionStart();
            bridge.InParam(41);
            if (branch == "invoke")
            {
                env.Dispose();
                bool threw = false;
                try { bridge.Invoke(1); } catch (InvalidOperationException) { threw = true; }
                Require(threw, "R14 invoke branch expected InvalidOperationException");
            }
            else
            {
                bridge.Invoke(1);
                env.Dispose();
                bool threw = false;
                try
                {
                    if (branch == "end") bridge.InvokeSessionEnd();
                    else if (branch == "end_result") _ = bridge.InvokeSessionEndWithResult<int>();
                    else if (branch == "out_param") bridge.OutParam<int>(0, out _);
                    else throw new ArgumentException(branch);
                }
                catch (InvalidOperationException)
                {
                    threw = true;
                }
                Require(threw, "R14 " + branch + " expected InvalidOperationException");
            }

            var probe = Task.Run(() =>
            {
                bool got = Monitor.TryEnter(envLock, TimeSpan.FromMilliseconds(750));
                if (got) Monitor.Exit(envLock);
                return got;
            });
            Require(probe.Wait(TimeSpan.FromSeconds(3)) && probe.Result,
                "R14 LOCK LEAK on branch=" + branch);
            Console.WriteLine("R14_OK|branch=" + branch);
            return 0;
        }
#endif

        static int RunCoreMatrix()
        {
            // R02, R03, R05, R06, R11 tested with EnableNativeFastPath both true and false
            foreach (bool fast in new[] { true, false })
            {
                bool saved = XZRuntimeOptions.EnableNativeFastPath;
                XZRuntimeOptions.EnableNativeFastPath = fast;
                try
                {
                    // R02: Array indexer/newindexer rejects 0.5, 2^32, -1, string, NaN; accepts 0 and 1.0
                    using (var env = new LuaEnv())
                    {
                        var arr = new int[] { 10, 20 };
                        env.Global.Set("a", arr);
                        var res = env.DoString(@"
                            local okW1 = pcall(function() a[0.5] = 77 end)
                            local okW2 = pcall(function() a[4294967296] = 88 end)
                            local okW3 = pcall(function() a[-1] = 99 end)
                            local okW4 = pcall(function() a['0'] = 66 end)
                            local okR1 = pcall(function() return a[0.5] end)
                            local okR2 = pcall(function() return a[4294967296] end)
                            local okR3 = pcall(function() return a[-1] end)
                            local okR4 = pcall(function() return a[0/0] end)
                            local okR5 = pcall(function() return a[1/0] end)
                            return okW1, okW2, okW3, okW4, okR1, okR2, okR3, okR4, okR5, a[0], a[1.0], a['0'] == nil and a[true] == nil
                        ");
                        for (int i = 0; i < 9; i++)
                            Require(!(bool)res[i], $"R02 fast={fast} check {i} unexpectedly succeeded");
                        Require(Convert.ToInt32(res[9]) == 10 && Convert.ToInt32(res[10]) == 20 && (bool)res[11],
                            $"R02 fast={fast} valid read mismatch");
                        Require(arr[0] == 10 && arr[1] == 20, $"R02 fast={fast} array mutated on failed write");
                    }

                    // R03: Lexicographic lossless-first overload ranking
                    using (var env = new LuaEnv())
                    {
                        var r = env.DoString(@"
                            local L = CS.Rev19.OverloadLab
                            return L.M(256, 1, 2, 3), L.M(256.0, 1, 2, 3), L.M(255, 1, 2, 3),
                                   L.N(256), L.N(256.0), L.N(255), L.OnlyByte(256)
                        ");
                        Require((string)r[0] == "float:256", $"R03 fast={fast} M(256) got {r[0]}");
                        Require((string)r[1] == "float:256", $"R03 fast={fast} M(256.0) got {r[1]}");
                        Require((string)r[2] == "byte:255", $"R03 fast={fast} M(255) got {r[2]}");
                        Require((string)r[3] == "object:256", $"R03 fast={fast} N(256) got {r[3]}");
                        Require((string)r[4] == "object:256", $"R03 fast={fast} N(256.0) got {r[4]}");
                        Require((string)r[5] == "byte:255", $"R03 fast={fast} N(255) got {r[5]}");
                        Require((string)r[6] == "onlybyte:0", $"R03 fast={fast} OnlyByte(256) got {r[6]}");
                    }

                    // R05: Generic LuaTable<IComparable, int> honors per-env custom pusher
                    using (var e1 = new LuaEnv())
                    using (var e2 = new LuaEnv())
                    {
                        GetTranslator(e1).RegisterPushAndGetAndUpdate<IComparable>(
                            (L, v) => LuaAPI.lua_pushstring(L, "k_" + v),
                            (IntPtr L, int idx, out IComparable val) => { val = LuaAPI.lua_tostring(L, idx); },
                            (L, idx, v) => { });
                        GetTranslator(e2).RegisterPushAndGetAndUpdate<IComparable>(
                            (L, v) => LuaAPI.lua_pushstring(L, "m_" + v),
                            (IntPtr L, int idx, out IComparable val) => { val = LuaAPI.lua_tostring(L, idx); },
                            (L, idx, v) => { });
                        e1.DoString("hp = 10; k_hp = 20");
                        e2.DoString("hp = 10; m_hp = 30");
                        IComparable key = "hp";
                        e1.Global.Get<IComparable, int>(key, out int v1);
                        e2.Global.Get<IComparable, int>(key, out int v2);
                        Require(v1 == 20, $"R05 fast={fast} e1 read got {v1}");
                        Require(v2 == 30, $"R05 fast={fast} e2 read got {v2}");
                        e1.Global.Set<IComparable, int>(key, 99);
                        e2.Global.Set<IComparable, int>(key, 88);
                        Require(e1.Global.Get<int>("hp") == 10 && e1.Global.Get<int>("k_hp") == 99,
                            $"R05 fast={fast} e1 write bypassed pusher");
                        Require(e2.Global.Get<int>("hp") == 10 && e2.Global.Get<int>("m_hp") == 88,
                            $"R05 fast={fast} e2 write bypassed pusher");
                    }

                    // R06: Cross-LuaEnv LuaTable rejected in DoString/LoadString; same-env coroutine allowed
                    using (var ea = new LuaEnv())
                    using (var eb = new LuaEnv())
                    {
                        var ta = ea.NewTable();
                        ta.Set("id", 1);
                        var tb = eb.NewTable();
                        tb.Set("id", 2);
                        IntPtr lb = GetRawL(eb);
                        int topBefore = LuaAPI.lua_gettop(lb);
                        bool threwDo = false;
                        try { eb.DoString("id = id + 10; return id", "ctx", ta); }
                        catch (InvalidOperationException) { threwDo = true; }
                        Require(threwDo, $"R06 fast={fast} cross-env DoString was not rejected");
                        Require(LuaAPI.lua_gettop(lb) == topBefore, $"R06 fast={fast} stack leaked on DoString reject");
                        bool threwLoad = false;
                        try { eb.LoadString("return id", "ctx", ta); }
                        catch (InvalidOperationException) { threwLoad = true; }
                        Require(threwLoad, $"R06 fast={fast} cross-env LoadString was not rejected");
                        Require(LuaAPI.lua_gettop(lb) == topBefore, $"R06 fast={fast} stack leaked on LoadString reject");
                        Require(ta.Get<int>("id") == 1 && tb.Get<int>("id") == 2,
                            $"R06 fast={fast} cross-env table mutated: ta={ta.Get<int>("id")} tb={tb.Get<int>("id")}");
                        // Same-env coroutine using ta MUST succeed
                        ea.Global.Set("tLocal", ta);
                        var coRes = ea.DoString(@"
                            local co = coroutine.create(function(t) return t.id + 5 end)
                            local ok, v = coroutine.resume(co, tLocal)
                            assert(ok)
                            return v
                        ");
                        Require(Convert.ToInt32(coRes[0]) == 6, $"R06 fast={fast} same-env coroutine failed");
                        ta.Dispose();
                        tb.Dispose();
                    }

                    // R11: Instance & static int fields obey RegisterCaster<int> identically, per-env isolated
                    using (var eCustom = new LuaEnv())
                    using (var ePlain = new LuaEnv())
                    {
                        GetTranslator(eCustom).RegisterCaster<int>((IntPtr L, int idx, out int val) =>
                        {
                            val = LuaAPI.xlua_tointeger(L, idx) + 100;
                        });
                        var p1 = new CasterProbe();
                        CasterProbe.StaticField = 0;
                        eCustom.Global.Set("p", p1);
                        eCustom.DoString("p.InstanceField = 7; CS.Rev19.CasterProbe.StaticField = 7");
                        Require(p1.InstanceField == 107 && CasterProbe.StaticField == 107,
                            $"R11 fast={fast} custom env diverged: inst={p1.InstanceField} static={CasterProbe.StaticField}");

                        var p2 = new CasterProbe();
                        CasterProbe.StaticField = 0;
                        ePlain.Global.Set("p", p2);
                        ePlain.DoString("p.InstanceField = 7; CS.Rev19.CasterProbe.StaticField = 7");
                        Require(p2.InstanceField == 7 && CasterProbe.StaticField == 7,
                            $"R11 fast={fast} plain env polluted: inst={p2.InstanceField} static={CasterProbe.StaticField}");
                    }
                }
                finally
                {
                    XZRuntimeOptions.EnableNativeFastPath = saved;
                }
            }

            // R07: Optional readonly `in` param + Nullable ref write-back + struct ref in-place update
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    local P = CS.Rev19.ParamLab
                    local r1 = { P.Pick() }
                    local r2 = { P.Pick(nil) }
                    local r3 = { P.Pick(3) }
                    local r4 = { P.DoubleIn(5) }
                    local r5 = { P.ClearRef(5) }
                    local b = CS.Rev19.RefBox(4)
                    local bOut = P.MutateStruct(b)
                    return #r1, r1[1], #r2, r2[1], #r3, r3[1], #r4, r4[1], #r5, r5[1] == nil, b.X, bOut.X
                ");
                Require(Convert.ToInt32(r[0]) == 1 && Convert.ToInt32(r[1]) == 7, "R07 Pick() failed");
                Require(Convert.ToInt32(r[2]) == 1 && Convert.ToInt32(r[3]) == 7, "R07 Pick(nil) failed");
                Require(Convert.ToInt32(r[4]) == 1 && Convert.ToInt32(r[5]) == 3, "R07 Pick(3) failed");
                Require(Convert.ToInt32(r[6]) == 1 && Convert.ToInt32(r[7]) == 10, "R07 DoubleIn(5) returned extra value");
                Require(Convert.ToInt32(r[8]) == 0 && (bool)r[9], "R07 ClearRef(5) failed");
                Require(Convert.ToInt32(r[10]) == 14 && Convert.ToInt32(r[11]) == 14, "R07 MutateStruct in-place broken");
            }

            // R08: xlua.release(boxedEnum) clears enumMap so re-pushing same enum value creates fresh valid userdata
            using (var env = new LuaEnv())
            {
                env.Global.Set("old", SampleEnum.Seven);
                Require(env.Global.Get<SampleEnum>("old") == SampleEnum.Seven, "R08 initial enum read failed");
                env.DoString("xlua.release(old)");
                env.Global.Set("again", SampleEnum.Seven);
                var same = env.DoString("return rawequal(old, again)");
                Require(!(bool)same[0], "R08 REGRESSION: rawequal(old, again) was true after release!");
                Require(env.Global.Get<SampleEnum>("again") == SampleEnum.Seven, "R08 re-pushed enum unreadable!");
                env.DoString("old = nil; collectgarbage('collect'); collectgarbage('collect')");
                env.Global.Set("third", SampleEnum.Seven);
                Require(env.Global.Get<SampleEnum>("third") == SampleEnum.Seven, "R08 post-GC enum unreadable!");
            }

            // R09: Normal method starting with op_ alongside real C# operator +
            using (var env = new LuaEnv())
            {
                var r = env.DoString(@"
                    local a = CS.Rev19.OpProbe()
                    local b = CS.Rev19.OpProbe()
                    local c = a + b
                    return a:Ping(), a:op_reset(), c.Val
                ");
                Require(Convert.ToInt32(r[0]) == 42 && Convert.ToInt32(r[1]) == 1 && Convert.ToInt32(r[2]) == 2,
                    "R09 op_reset/operator+ mismatch");
            }

            // R10: Failed DelayWrapLoader recovers after re-registering valid loader
            using (var env = new LuaEnv())
            {
                int calls = 0;
                GetTranslator(env).DelayWrapLoader(typeof(DelayProbe), L =>
                {
                    ++calls;
                    throw new InvalidOperationException("busy");
                });
                var r1 = env.DoString("return pcall(xlua.import_type, 'Rev19.DelayProbe')");
                Require(!(bool)r1[0], "R10 first failing loader unexpectedly succeeded");
                GetTranslator(env).DelayWrapLoader(typeof(DelayProbe), L =>
                {
                    ++calls;
                    Utils.ReflectionWrap(L, typeof(DelayProbe), false);
                });
                var r2 = env.DoString(@"
                    local ok, imported = pcall(xlua.import_type, 'Rev19.DelayProbe')
                    return ok, imported, CS.Rev19.DelayProbe ~= nil, CS.Rev19.DelayProbe():Ping()
                ");
                Require((bool)r2[0] && (bool)r2[1] && (bool)r2[2] && Convert.ToInt32(r2[3]) == 99 && calls == 2,
                    $"R10 recovery failed: calls={calls}");
            }

            // R13: LoadString<T> and LuaFunction.Call restore Lua stack top on cast/arity error
            using (var env = new LuaEnv())
            {
                IntPtr rawL = GetRawL(env);
                Require(LuaAPI.lua_gettop(rawL) == 0, "R13 initial top != 0");
                for (int i = 0; i < 2; i++)
                {
                    bool threw = false;
                    try { env.LoadString<Func<Guid>>("return 7"); }
                    catch (InvalidCastException) { threw = true; }
                    Require(threw, "R13 LoadString<Func<Guid>> expected InvalidCastException");
                    Require(LuaAPI.lua_gettop(rawL) == 0, $"R13 LoadString leaked stack (iter {i}): top={LuaAPI.lua_gettop(rawL)}");
                }
                var fn = env.DoString("return function() return 7, 'extra' end")[0] as LuaFunction;
                bool threwCall = false;
                try { fn.Call(Array.Empty<object>(), new[] { typeof(int) }); }
                catch (InvalidOperationException) { threwCall = true; }
                Require(threwCall, "R13 LuaFunction.Call expected InvalidOperationException on extra return");
                Require(LuaAPI.lua_gettop(rawL) == 0, $"R13 LuaFunction.Call leaked stack: top={LuaAPI.lua_gettop(rawL)}");
                var okCall = fn.Call(Array.Empty<object>(), new[] { typeof(int), typeof(string) });
                Require(Convert.ToInt32(okCall[0]) == 7 && (string)okCall[1] == "extra", "R13 subsequent valid Call failed");
                Require(LuaAPI.lua_gettop(rawL) == 0, "R13 top != 0 after valid Call");
                fn.Dispose();
            }

            // R15: Event remove throw-before (retained for retry), throw-after (no replay), opaque (reports indeterminate), siblings detached
            {
                // Order A: throw BEFORE remove + healthy sibling
                var envA = new LuaEnv();
                var h1 = new HealthyEventHost();
                var pBefore = new ThrowBeforeRemoveHost();
                envA.Global.Set("h", h1);
                envA.Global.Set("p", pBefore);
                envA.DoString("local cb = function() end; h:Ping('+', cb); p:E('+', cb)");
                Require(h1.ListenerCount == 1 && pBefore.ListenerCount == 1, "R15-A setup failed");
                envA.DetachEvents();
                Require(h1.ListenerCount == 0, "R15-A healthy sibling was NOT detached");
                Require(pBefore.RemoveCalls == 1 && pBefore.ListenerCount == 1, "R15-A first remove state wrong");
                envA.DetachEvents();
                Require(pBefore.RemoveCalls == 2 && pBefore.ListenerCount == 0, "R15-A second DetachEvents did NOT retry!");
                envA.Dispose();

                // Order B: throw AFTER remove (confirmed detached -> MUST NOT replay!)
                var envB = new LuaEnv();
                var pAfter = new ThrowAfterRemoveHost();
                envB.Global.Set("p", pAfter);
                envB.DoString("p:E('+', function() end)");
                envB.DetachEvents();
                Require(pAfter.RemoveCalls == 1 && pAfter.ListenerCount == 0, "R15-B first remove state wrong");
                envB.DetachEvents();
                Require(pAfter.RemoveCalls == 1, "R15-B REGRESSION: replayed already-effective remove accessor!");
                envB.Dispose();

                // Order C: opaque non-Delegate backing store -> reports indeterminate AND detaches sibling
                var envC = new LuaEnv();
                var h3 = new HealthyEventHost();
                var pOpaque = new OpaqueRemoveHost();
                envC.Global.Set("h", h3);
                envC.Global.Set("p", pOpaque);
                envC.DoString("local cb = function() end; h:Ping('+', cb); p:E('+', cb)");
                bool threwInd = false;
                try { envC.DetachEvents(); }
                catch (InvalidOperationException) { threwInd = true; }
                Require(threwInd, "R15-C opaque remove failure did not report indeterminate state");
                Require(h3.ListenerCount == 0, "R15-C healthy sibling was NOT detached");
                pOpaque.ClearManual();
                envC.Dispose();
            }

            // R17: GetInPath / SetInPath with embedded NUL byte
            using (var env = new LuaEnv())
            {
                env.DoString("stats = { hp = 10, ['hp' .. string.char(0) .. 'backup'] = 20 }");
                string nulPath = "stats.hp\0backup";
                int got = env.Global.GetInPath<int>(nulPath);
                Require(got == 20, $"R17 GetInPath embedded NUL got {got}, expected 20");
                env.Global.SetInPath(nulPath, 99);
                var check = env.DoString("return stats.hp, stats['hp' .. string.char(0) .. 'backup']");
                Require(Convert.ToInt32(check[0]) == 10 && Convert.ToInt32(check[1]) == 99,
                    $"R17 SetInPath corrupted prefix key: hp={check[0]}, backup={check[1]}");
            }

            // R18: Tick during StopGc() / collectgarbage('stop') must NOT settle uncollected growth
            {
                int RunPacingProbe(bool tickWhileStopped, bool stopViaLua)
                {
                    using (var env = new LuaEnv())
                    {
                        env.FullGc();
                        env.Tick();
                        if (stopViaLua) env.DoString("collectgarbage('stop')");
                        else env.StopGc();
                        env.DoString("local garbage = string.rep('x', 1024 * 1024)");
                        if (tickWhileStopped) env.Tick();
                        if (stopViaLua) env.DoString("collectgarbage('restart')");
                        else env.RestartGc();
                        for (int i = 0; i < 5; i++) env.Tick();
                        return env.Memroy;
                    }
                }
                int ctrl = RunPacingProbe(false, false);
                int stoppedCs = RunPacingProbe(true, false);
                int stoppedLua = RunPacingProbe(true, true);
                Require(stoppedCs < 300 && stoppedLua < 300,
                    $"R18 paused Tick settled growth prematurely: ctrl={ctrl} KiB, stoppedCs={stoppedCs} KiB, stoppedLua={stoppedLua} KiB");
            }

            Console.WriteLine("CORE_MATRIX_OK");
            return 0;
        }

#if !THREAD_SAFE && !HOTFIX_ENABLE
        static int RunNoThreadSafeMatrix()
        {
            // R04: Lua table -> DTO must NOT overwrite public static fields or readonly fields; preserves inherited fields
            OrderDto.DefaultPrice = 100;
            using (var e1 = new LuaEnv())
            using (var e2 = new LuaEnv())
            {
                e1.DoString("order = { Amount = 2, BaseTag = 9, DefaultPrice = 7, ReadonlyId = 99 }");
                var o1 = e1.Global.Get<OrderDto>("order");
                Require(o1.Amount == 2 && o1.BaseTag == 9 && o1.ReadonlyId == 5, "R04 e1 DTO fields wrong");
                Require(OrderDto.DefaultPrice == 100, $"R04 REGRESSION: static DefaultPrice mutated to {OrderDto.DefaultPrice}!");
                e2.DoString("order = { Amount = 4, BaseTag = 11, DefaultPrice = 55 }");
                var o2 = e2.Global.Get<OrderDto>("order");
                Require(o2.Amount == 4 && o2.BaseTag == 11 && OrderDto.DefaultPrice == 100, "R04 e2 DTO static leaked!");
            }

            // R12: GetKeys() / GetKeys<T>() restore Lua stack top on break, full enum, throw, and First()
            using (var env = new LuaEnv())
            {
                IntPtr rawL = GetRawL(env);
                var tbl = env.NewTable();
                tbl.Set("a", 1);
                tbl.Set("b", 2);
                tbl.Set("c", 3);
                Require(LuaAPI.lua_gettop(rawL) == 0, "R12 initial top != 0");

                foreach (var k in tbl.GetKeys<string>()) break;
                Require(LuaAPI.lua_gettop(rawL) == 0, $"R12 GetKeys<string> break leaked stack: {LuaAPI.lua_gettop(rawL)}");

                foreach (var k in tbl.GetKeys()) break;
                Require(LuaAPI.lua_gettop(rawL) == 0, $"R12 GetKeys break leaked stack: {LuaAPI.lua_gettop(rawL)}");

                var allKeys = tbl.GetKeys<string>().ToList();
                Require(allKeys.Count == 3 && LuaAPI.lua_gettop(rawL) == 0, "R12 full enum failed");

                var first = tbl.GetKeys<string>().First();
                Require(!string.IsNullOrEmpty(first) && LuaAPI.lua_gettop(rawL) == 0, "R12 First() leaked stack");

                bool caught = false;
                try
                {
                    foreach (var k in tbl.GetKeys<string>())
                        throw new InvalidOperationException("consumer-boom");
                }
                catch (InvalidOperationException) { caught = true; }
                Require(caught && LuaAPI.lua_gettop(rawL) == 0, "R12 consumer throw leaked stack");
                tbl.Dispose();
            }

            Console.WriteLine("NO_TS_MATRIX_OK");
            return 0;
        }
#endif

#if XZLUA_INLINE_VECTORS && !XZLUA_BOXED_VECTORS
        sealed class InlineVec3Adapter : ObjectTranslator.ValueBindings
        {
            int vec3Id = -1;
            public InlineVec3Adapter(ObjectTranslator t) : base(t)
            {
                t.RegisterPushAndGetAndUpdate<Vector3>(PushVector3, GetVector3, UpdateVector3);
                Publish();
            }
            static void PackVec3(IntPtr buff, Vector3 v)
            {
                CopyByValue.Pack(buff, 0, v.x);
                CopyByValue.Pack(buff, 4, v.y);
                CopyByValue.Pack(buff, 8, v.z);
            }
            static Vector3 UnpackVec3(IntPtr buff)
            {
                CopyByValue.UnPack(buff, 0, out float x);
                CopyByValue.UnPack(buff, 4, out float y);
                CopyByValue.UnPack(buff, 8, out float z);
                return new Vector3(x, y, z);
            }
            void PushVector3(IntPtr L, Vector3 val)
            {
                if (vec3Id == -1) vec3Id = Owner.GetTypeId(L, typeof(Vector3));
                if (WriteVector(L, 0, vec3Id, val, 3)) return;
                IntPtr buff = LuaAPI.xlua_pushstruct(L, 12, vec3Id);
                PackVec3(buff, val);
            }
            void GetVector3(IntPtr L, int index, out Vector3 val)
            {
                LuaTypes t = LuaAPI.lua_type(L, index);
                if (t == LuaTypes.LUA_TUSERDATA)
                {
                    if (vec3Id == -1) vec3Id = Owner.GetTypeId(L, typeof(Vector3));
                    if (ReadVector(L, index, 3, out float vx, out float vy, out float vz) != 0)
                    {
                        val = new Vector3(vx, vy, vz);
                        return;
                    }
                    IntPtr buff = LuaAPI.lua_touserdata(L, index);
                    val = UnpackVec3(buff);
                }
                else
                {
                    val = (Vector3)Cast(L, index, typeof(Vector3));
                }
            }
            void UpdateVector3(IntPtr L, int index, Vector3 val)
            {
                if (WriteVector(L, index, vec3Id, val, 3)) return;
                IntPtr buff = LuaAPI.lua_touserdata(L, index);
                PackVec3(buff, val);
            }
        }

        static int RunInlineVectorMatrix()
        {
            // R16: xlua.setmetatable on Vector3 updates BOTH pre-existing inline v1 and newly pushed v2
            using (var env = new LuaEnv())
            {
                _ = new InlineVec3Adapter(GetTranslator(env));
                env.Global.Set("v1", new Vector3(1f, 2f, 3f));
                // Confirm v1 is genuinely an inline zvec3 (lua_touserdata == IntPtr.Zero while lua_type == LUA_TUSERDATA)!
                IntPtr rawL = GetRawL(env);
                LuaAPI.xlua_getglobal(rawL, "v1");
                Require(LuaAPI.lua_type(rawL, -1) == LuaTypes.LUA_TUSERDATA && LuaAPI.lua_touserdata(rawL, -1) == IntPtr.Zero,
                    "R16 setup failed: v1 was not pushed as an inline zvec3!");
                LuaAPI.lua_pop(rawL, 1);

                env.DoString(@"
                    V = CS.UnityEngine.Vector3
                    NEW_MT = { __index = function() return 42 end }
                    xlua.setmetatable(V, NEW_MT)
                ");
                env.Global.Set("v2", new Vector3(4f, 5f, 6f));
                var r = env.DoString(@"
                    return xlua.getmetatable(V) == NEW_MT,
                           getmetatable(v2) == NEW_MT,
                           v2.x,
                           getmetatable(v1) == NEW_MT,
                           v1.x
                ");
                Require((bool)r[0], "R16 xlua.getmetatable(V) != NEW_MT");
                Require((bool)r[1], "R16 getmetatable(v2) != NEW_MT");
                Require(Convert.ToInt32(r[2]) == 42, $"R16 v2.x got {r[2]}, expected 42");
                Require((bool)r[3], "R16 pre-existing getmetatable(v1) != NEW_MT");
                Require(Convert.ToInt32(r[4]) == 42, $"R16 pre-existing v1.x got {r[4]}, expected 42");
                var v1Back = env.Global.Get<Vector3>("v1");
                var v2Back = env.Global.Get<Vector3>("v2");
                Require(v1Back.x == 1f && v1Back.y == 2f && v1Back.z == 3f, "R16 v1 C# readback broken");
                Require(v2Back.x == 4f && v2Back.y == 5f && v2Back.z == 6f, "R16 v2 C# readback broken");
            }

            // R19: Cold path vs warmed IC vs E2 JIT int64->double->float rounding parity
            using (var env = new LuaEnv())
            {
                _ = new InlineVec3Adapter(GetTranslator(env));
                var r = env.DoString(@"
                    local t = CS.UnityEngine.Vector3(1, 2, 3)
                    local cases = {
                        { 18014399583223808, 18014398509481984 }, -- exact midpoint (rounds to even)
                        { 18014399583223809, 18014398509481984 }, -- midpoint+1 (double ULP=4 -> rounds to midpoint -> even!)
                        { 18014399583223810, 18014398509481984 }, -- midpoint+2 (exact double tie -> rounds to even midpoint -> even!)
                        { 18014399583223811, 18014400656965632 }, -- midpoint+3 (rounds up in double -> above midpoint -> rounds up!)
                    }
                    for _, c in ipairs(cases) do
                        local input, expect = c[1], c[2]
                        for i = 1, 100 do
                            t.x = input
                            local got = math.tointeger(t.x)
                            assert(got == expect, string.format('R19 field iter=%d input=%d got=%s expect=%d', i, input, tostring(got), expect))
                        end
                    end
                    -- Also verify hot Vector3 constructor IC & E2 JIT JOP_MAKE_ZVEC3_IMM!
                    local okCtor = true
                    for i = 1, 100 do
                        local v = CS.UnityEngine.Vector3(18014399583223809, 0, 0)
                        if math.tointeger(v.x) ~= 18014398509481984 then
                            okCtor = false
                            break
                        end
                    end
                    return okCtor
                ");
                Require((bool)r[0], "R19 hot Vector3 constructor IC/JIT rounding diverged!");
            }

            Console.WriteLine("INLINE_VEC_MATRIX_OK");
            return 0;
        }
#endif

        public static int Main(string[] args)
        {
            GC.KeepAlive(typeof(System.MonoType));
            string mode = args.Length > 0 ? args[0] : "core";
            if (mode == "r01_paramless") return RunR01(true);
            if (mode == "r01_bool") return RunR01(false);
#if HOTFIX_ENABLE
            if (mode.StartsWith("r14_")) return RunR14(mode.Substring(4));
#endif
            if (mode == "core") return RunCoreMatrix();
#if !THREAD_SAFE && !HOTFIX_ENABLE
            if (mode == "no_ts") return RunNoThreadSafeMatrix();
#endif
#if XZLUA_INLINE_VECTORS && !XZLUA_BOXED_VECTORS
            if (mode == "inline_vec") return RunInlineVectorMatrix();
#endif
            throw new ArgumentException("Unknown mode: " + mode);
        }
    }
}
'''


def _compile_driver(ed: Path, work: Path, runtime_dll: Path, name: str, defines: list[str], extra_refs: list[Path]):
    drv_cs = work / f'{name}.cs'
    drv_cs.write_text(DRIVER_CS, encoding='utf8')
    rc, out, dll = csc_matrix._run_csc(
        ed, work, name, [drv_cs],
        [*extra_refs, runtime_dll], defines, target='exe',
    )
    if rc != 0:
        raise RuntimeError(f'{name} compile failed:\n{out}')
    (work / f'{name}.runtimeconfig.json').write_text(
        json.dumps({
            'runtimeOptions': {
                'tfm': 'net6.0',
                'framework': {'name': 'Microsoft.NETCore.App', 'version': '6.0.21'},
            }
        }, indent=2) + '\n', encoding='utf8',
    )
    return dll


class RuntimeReview19RegressionsTest(unittest.TestCase):
    def test_r01_through_r19_across_engines_and_all_macro_blindspots(self):
        ed = csc_matrix.find_unity_editor_data()
        if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
            self.skipTest('Unity 2022.3 NetCoreRuntime not installed on this host')

        dotnet = ed / 'NetCoreRuntime/dotnet.exe'
        dlls = funplus_upm.resolve_win64_dlls()

        with scratch() as tmp:
            work = Path(tmp)
            live_pkg = funplus_upm.stage_managed_tree(work / 'live-pkg')
            rt_dir = live_pkg / 'Runtime'
            rt_files = sorted(rt_dir.rglob('*.cs'))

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
            self.assertEqual(rc, 0, f'UnityEngineShim compile failed:\n{out}')
            base_refs = [*net6_refs, shim_dll]

            def build_variant(tag: str, defines: list[str]):
                vdir = work / f'var-{tag}'
                vdir.mkdir(parents=True)
                shutil.copy2(shim_dll, vdir / shim_dll.name)
                rc_r, out_r, rt_dll = csc_matrix._run_csc(ed, vdir, 'XZLua.Runtime', rt_files, base_refs, defines)
                self.assertEqual(rc_r, 0, f'{tag} Runtime compile failed:\n{out_r}')
                drv_dll = _compile_driver(ed, vdir, rt_dll, f'Rev19_{tag}', defines, base_refs)
                return vdir, drv_dll

            def run_sub(vdir: Path, drv_dll: Path, engine_tag: str, mode: str, expected_marker: str, timeout_s: int = 12):
                shutil.copy2(dlls[engine_tag], vdir / 'xlua.dll')
                proc = subprocess.run(
                    [str(dotnet), str(drv_dll), mode],
                    cwd=vdir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding='utf8', errors='replace', timeout=timeout_s,
                )
                self.assertEqual(
                    proc.returncode, 0,
                    f'[{vdir.name}/{engine_tag}/{mode}] failed (rc={proc.returncode}):\n{proc.stdout}',
                )
                self.assertIn(expected_marker, proc.stdout, f'missing {expected_marker} in:\n{proc.stdout}')

            base_defs = ['UNITY_2022_3_OR_NEWER', 'UNITY_STANDALONE_WIN', 'UNITY_64',
                         'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1']

            # Variant 1: THREAD_SAFE (default boxed) -> R01 subprocesses + full core matrix across D+/E1/E2
            ts_dir, ts_drv = build_variant('ts', [*base_defs, 'THREAD_SAFE'])
            for eng in ('bridge', 'aot', 'jit'):
                run_sub(ts_dir, ts_drv, eng, 'r01_paramless', 'R01_OK|paramless=True', timeout_s=10)
                run_sub(ts_dir, ts_drv, eng, 'r01_bool', 'R01_OK|paramless=False', timeout_s=10)
                run_sub(ts_dir, ts_drv, eng, 'core', 'CORE_MATRIX_OK', timeout_s=20)

            # Variant 2: HOTFIX_ENABLE -> R01 + R14 lock-leak branches (end, end_result, out_param, invoke)
            hf_dir, hf_drv = build_variant('hotfix', [*base_defs, 'HOTFIX_ENABLE'])
            run_sub(hf_dir, hf_drv, 'aot', 'r01_paramless', 'R01_OK|paramless=True', timeout_s=10)
            run_sub(hf_dir, hf_drv, 'aot', 'r01_bool', 'R01_OK|paramless=False', timeout_s=10)
            for branch in ('end', 'end_result', 'out_param', 'invoke'):
                run_sub(hf_dir, hf_drv, 'aot', f'r14_{branch}', f'R14_OK|branch={branch}', timeout_s=10)

            # Variant 3: NO THREAD_SAFE / NO HOTFIX_ENABLE -> R04 + R12 across D+/E1/E2
            nots_dir, nots_drv = build_variant('nots', [*base_defs])
            for eng in ('bridge', 'aot', 'jit'):
                run_sub(nots_dir, nots_drv, eng, 'no_ts', 'NO_TS_MATRIX_OK', timeout_s=15)

            # Variant 4: XZLUA_INLINE_VECTORS (E1 & E2) -> R16 + R19 (with Vector3 pusher registered!)
            iv_dir, iv_drv = build_variant('inlinevec', [*base_defs, 'THREAD_SAFE', 'XZLUA_INLINE_VECTORS'])
            for eng in ('aot', 'jit'):
                run_sub(iv_dir, iv_drv, eng, 'inline_vec', 'INLINE_VEC_MATRIX_OK', timeout_s=15)


if __name__ == '__main__':
    unittest.main()
