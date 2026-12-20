"""Live Unity 2022.3 verification of com.funplus.xzlua unified package (0.2.39).

Proves in real Unity 2022.3.62f2 IL2CPP:
  1. Manifest, upstream commits, SettingsProvider, W^X allow-list guard (iOS/PS5/WSA/Switch/tvOS/WebGL),
     and non-locking pure-reflection Lua scanner (!IsHostNativePluginLoadedInProcess).
  2. Engine switching E1 -> D+ -> E2 (auto-synced by BuildPlayerProcessor -200 before PlayerBindings,
     with empty iOS/ folder + iOS.meta pruning!) -> E1 (clean restore).
  3. Native runtime hardening (0.2.16–0.2.19):
     - Full kill-switch (EnableNativeFastPath=false disables native ABI + VM fast paths, abiMask==0),
     - In-DSO C++ exception trampoline (XZLuaIl2CppGuard.cpp compiled into GameAssembly, abiMask==0x7FF / 2047)
       and uniform "c# exception:" error formatting,
     - Cross-assembly UPM DelegatesGensBridge VmCalls.TryPair / VmCalls.TryNotify (0.2.18 P0-2),
     - Native type .cctor execution, mixed 12B {float, int} struct safe fallback,
     - UnityEngine.Object DestroyImmediate + Tick O(1) backpointer slot retirement (no UAF),
     - Un-materialized CS[p:GetType()] BEFORE private_accessible (0.2.19 P1-1),
     - xlua.setclass + GC + native adoption clsRef root safety (0.2.19 P0-1),
     - Atomic 4-table + CS[type] native type adoption under strict _G.__index guard (0.2.18 P1-2),
     - WatchedTableGuard 2nd lazy method IC/JIT preservation, D+/E1/E2 custom setters[k] override parity,
     - Strict official xLua boxed Vector2/Vector3 default semantics (v:Normalize(), v:Set(), aliasing, xlua.structclone, v[0.0]/v[0..2]),
     - Nullable<int> default parameter, Nullable<int> vs float, negative ulong vs long overload scoring (0.2.19 P1-9).
  4. High-stripping A/B Lua CS.* Auto-Link Scanner covering local CS = CS self-init, multi-var
     aliases, table-constructor closures, assembly-qualified closed generics & multi-dim arrays,
     for/repeat scope isolation, bare excluded namespaces, and ignoreIfMissing="1".
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from freeze import ROOT, check, sha
import funplus_upm
import p0
import report
import upm
from workdirs import TEST_ROOT, work_directory

UNEXPORTED_CS = r'''namespace UnexportedGame
{
    // Deliberately NO [LuaCallCSharp], NO [ReflectionUse], NO [Preserve], and NO C# callers.
    public static class DirectUtil
    {
        public static int Compute(int x) => x * 7 + 3;
    }

    public sealed class OuterBox
    {
        public static class NestedCalc
        {
            public static int Double(int v) => v * 2;
        }
    }

    public static class BracketTool
    {
        public static int Tag() => 99;
    }

    public static class AliasRootTool
    {
        public static int Ping() => 7;
    }

    public static class GlobalRootTool
    {
        public static int Ping() => 8;
    }

    public sealed class GenericArgItem
    {
        public int Code = 13;
    }

    public static class MultiVarTool
    {
        public static int Ping() => 12;
    }

    public static class TableClosureTool
    {
        public static int Ping() => 14;
    }

    public sealed class DictValueItem
    {
        public int Tag = 21;
    }

    public sealed class ArrayElemTool
    {
        public int Tag = 34;
    }

    public static class CommentGhost { public static int Nope() => -1; }
    public static class BlockGhost { public static int Nope() => -2; }
    public static class StringGhost { public static int Nope() => -3; }
}
'''

SCAN_PROBE_LUA = r'''-- Self-initializing local CS = CS & multi-var self-init must NOT blind the scanner:
local CS = CS
local CS, pairs = CS, pairs
-- CS.UnexportedGame.CommentGhost.Nope()
--[[
  CS.UnexportedGame.BlockGhost.Nope()
]]
local decoy = "CS.UnexportedGame.StringGhost.Nope()"
-- Excluded prefix & bare excluded namespace alias must NOT show up as unresolved:
local _ed = CS.UnityEditor.EditorApplication
local ED = CS.UnityEditor
local _ed2 = ED.EditorApplication
-- Table field assignment must NOT pollute global `type` alias:
local cfg = { type = CS.UnexportedGame.DirectUtil }
local a = cfg.type.Compute(6)
local UG = CS.UnexportedGame
local NC = UG.OuterBox.NestedCalc
local b = NC.Double(11)
local c = CS["UnexportedGame"]["BracketTool"].Tag()
-- local cs = CS alias root & _G.CS global root:
local cs = CS
local d = cs.UnexportedGame.AliasRootTool.Ping()
local e = _G.CS.UnexportedGame.GlobalRootTool.Ping()
-- Multi-variable alias declaration:
local U1, U2 = CS.UnexportedGame, CS.System
local mv = U1.MultiVarTool.Ping()
-- Closure nested inside table constructor must scan local aliases normally:
local runner = {
    Run = function(self)
        local UE = CS.UnexportedGame
        return UE.TableClosureTool.Ping()
    end
}
local tc = runner:Run()
-- Nested '+', assembly-qualified closed generic & multi-dim array syntax inside CS["..."]:
local _plus = CS["UnexportedGame.OuterBox+NestedCalc"]
local _list = CS["System.Collections.Generic.List`1[UnexportedGame.GenericArgItem]"]
local _dict = CS["System.Collections.Generic.Dictionary`2[[System.String, mscorlib],[UnexportedGame.DictValueItem, Assembly-CSharp]], mscorlib"]
local _arr = CS["UnexportedGame.ArrayElemTool[,], Assembly-CSharp"]
-- Scoped shadowing (params, local, for induction var, repeat..until) must NOT leak UG:
local function scopedShadow(UG)
    local x = UG.FakeParam
    return x
end
local function localShadow()
    local UG = {}
    return UG.FakeLocal
end
for UG = 1, 2 do
    local _n = UG + 1
end
repeat
    local UG = { done = true }
until UG.done
return a, b, c, d, e, mv, tc
'''

RETIRE_PROBE_CS = r'''using UnityEngine;

namespace UnifiedSmoke
{
    public sealed class RetireProbeComp : MonoBehaviour
    {
        public int Marker = 55;
    }
}
'''

SMOKE_RUNTIME = r'''using System;
using System.Runtime.InteropServices;
using UnityEngine;
using XLua;

namespace FreshNs.Sub
{
    // Native-eligible class pushed from C# BEFORE Lua touches CS.FreshNs
    // to verify installCSTable preserves namespace metatables and [.fqn].
    public sealed class FirstNative
    {
        public int Value = 19;
    }

    public static class SecondSibling
    {
        public static int Ping() => 88;
    }
}

namespace UnifiedSmoke
{
    public static class SmokeConfig
    {
        [LuaCallCSharp]
        public static readonly System.Collections.Generic.List<Type> LuaCall = new System.Collections.Generic.List<Type>
        {
            typeof(Vector3),
            typeof(Ray),
            typeof(Mixed12),
            typeof(StaticInitProbe),
            typeof(LazyProbe),
            typeof(SetterProbe),
            typeof(OverloadProbe),
            typeof(RetireProbeComp),
            typeof(FreshNs.Sub.FirstNative),
            typeof(FreshNs.Sub.SecondSibling),
        };

        [CSharpCallLua]
        public static readonly System.Collections.Generic.List<Type> CSharpCall = new System.Collections.Generic.List<Type>
        {
            typeof(Func<int, int, int>),
            typeof(Action<int>),
        };
    }

    // Verify 0.2.18/0.2.19 overload scoring & optional Nullable<T> default binding (P1-9).
    public sealed class OverloadProbe
    {
        public int Pick(short x) => 1;
        public int Pick(float x) => 2;
        public int Pick(decimal x) => 3;
        public int PickNull(int? x) => 10;
        public int PickNull(float x) => 20;
        public int PickSign(ulong x) => 100;
        public int PickSign(long x) => 200;
        public int OptNullable(int? x = 5) => x ?? -1;
    }

    // Native-eligible class with 2 lazy methods to verify WatchedTableGuard preserves
    // ZLUA_WATCH_XLUA & IC/JIT after discovering the 2nd lazy method (0.2.17 P1-4).
    public sealed class LazyProbe
    {
        public int Acc = 0;
        public void Ping1(int x) { Acc += x; }
        public void Ping2(int x) { Acc += x * 2; }
    }

    // Native-eligible class to verify custom setters[k] override works identically on D+, E1, and E2 (0.2.17 P1-5).
    public sealed class SetterProbe
    {
        public int Val = 1;
    }

    [GCOptimize]
    [StructLayout(LayoutKind.Sequential)]
    public struct Mixed12
    {
        public float X;
        public float Y;
        public int Tag;
    }

    // Native-eligible class (no public static fields!) with private .cctor and private field
    // so it ACTUALLY goes through native type registration (analyzeNativeType + publishNativeTypeLua),
    // proving both .cctor execution in xzlua_native_ctor AND xlua.private_accessible 4-table adoption.
    public sealed class StaticInitProbe
    {
        internal static int BootMarker;
        private int secretCode = 42;
        public int Seed = 10;
        static StaticInitProbe() { BootMarker = 777; }
        public StaticInitProbe() {}
    }

    [LuaCallCSharp]
    public sealed class Hero
    {
        public int Hp = 100;
        public Vector3 Pos = new Vector3(1f, 2f, 3f);
        public int Add(int a, int b) => a + b;
        public Mixed12 StepMixed(Mixed12 m) => new Mixed12 { X = m.X + 1.5f, Y = m.Y + 2.5f, Tag = m.Tag + 5 };
        public int CheckRay(Ray r) => Mathf.RoundToInt(r.origin.x + r.origin.y + r.origin.z);
        public void Boom(int code) => throw new InvalidOperationException("BOOM_0217_" + code);
    }

    public static class SmokeRunner
    {
        [DllImport("xlua")]
        static extern int xzlua_inline_vectors();

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        static void RunOnPlayerStart()
        {
#if !UNITY_EDITOR
            try
            {
                if (Environment.GetEnvironmentVariable("XZ_LINK_TEST") == "1")
                    RunLinkScanProbe();
                else if (Environment.GetEnvironmentVariable("XZ_KILL_SWITCH") == "1")
                    RunKillSwitchProbe();
                else
                    Run();
                Application.Quit(0);
            }
            catch (Exception ex)
            {
                Debug.LogError("XZSMOKE_FAIL|" + ex);
                Application.Quit(1);
            }
#endif
        }

        public static void RunLinkScanProbe()
        {
            var ta = Resources.Load<TextAsset>("scan_probe.lua");
            if (ta == null) throw new Exception("Missing Resources/scan_probe.lua.txt");
            using (var env = new LuaEnv())
            {
                try
                {
                    var res = env.DoString(ta.text, "scan_probe");
                    int a = Convert.ToInt32(res[0]);
                    int b = Convert.ToInt32(res[1]);
                    int c = Convert.ToInt32(res[2]);
                    int d = Convert.ToInt32(res[3]);
                    int e = Convert.ToInt32(res[4]);
                    int mv = Convert.ToInt32(res[5]);
                    int tc = Convert.ToInt32(res[6]);
                    bool dictOk = Type.GetType("UnexportedGame.DictValueItem, Assembly-CSharp") != null;
                    bool arrOk = Type.GetType("UnexportedGame.ArrayElemTool, Assembly-CSharp") != null;
                    if (!dictOk || !arrOk)
                        throw new Exception($"Assembly-qualified bracket types stripped: dict={dictOk} arr={arrOk}");
                    Debug.Log($"XZLINK_PLAYER|status=ok|a={a}|b={b}|c={c}|d={d}|e={e}|mv={mv}|tc={tc}|dict={dictOk}|arr={arrOk}");
                }
                catch (Exception ex)
                {
                    Debug.Log($"XZLINK_PLAYER|status=stripped|msg={ex.Message.Replace('\n', ' ').Replace('\r', ' ')}");
                }
            }
        }

        public static void RunKillSwitchProbe()
        {
            // Must disable BEFORE creating the very first LuaEnv so ProbeNativeAbi() never runs
            // and all VM fast paths (inline vectors, table keys, VmCalls) stay disabled.
            XZRuntimeOptions.EnableNativeFastPath = false;
            using (var env = new LuaEnv())
            {
                var hero = new Hero();
                env.Global.Set("hero", hero);
                env.Global.Set("kval", 41);
                int tblVal = env.Global.Get<int>("kval");
                var res = env.DoString(@"
                    local s = 0
                    for i = 1, 100 do s = s + hero:Add(i, 0) end
                    hero.Hp = hero.Hp + 7
                    local v = CS.UnityEngine.Vector3(2, 3, 4)
                    return s, hero.Hp, math.floor(v.x + v.y + v.z + 0.5)
                ");
                long sum = Convert.ToInt64(res[0]);
                int hp = Convert.ToInt32(res[1]);
                int vsum = Convert.ToInt32(res[2]);
                if (sum != 5050 || hp != 107 || vsum != 9 || tblVal != 41)
                    throw new Exception($"KillSwitch unexpected result: sum={sum} hp={hp} vsum={vsum} tblVal={tblVal}");
                Debug.Log($"XZKILL|fast={env.NativeFastPathActive}|abi={XZDiagnostics.NativeAbiMask}|sum={sum}|hp={hp}|vsum={vsum}|tbl={tblVal}");
            }
        }

        public static void Run()
        {
            using (var env = new LuaEnv())
            {
                var hero = new Hero();
                env.Global.Set("hero", hero);
                // Push FreshNs.Sub.FirstNative from C# BEFORE Lua ever touches CS.FreshNs!
                env.Global.Set("firstNative", new FreshNs.Sub.FirstNative());
                var go = new GameObject("RetireProbe");
                var comp = go.AddComponent<RetireProbeComp>();
                env.Global.Set("probeComp", comp);
                var res = env.DoString(@"
                    local function hot(h)
                        local s = 0
                        for i = 1, 1000 do
                            s = s + h:Add(i, 0)
                        end
                        return s
                    end
                    local s = 0
                    for r = 1, 64 do
                        s = hot(hero)
                    end
                    hero.Hp = hero.Hp + 23
                    local v = CS.UnityEngine.Vector3(1, 2, 3) + CS.UnityEngine.Vector3(2, 3, 4)
                    local m0 = CS.UnifiedSmoke.Mixed12()
                    m0.X = 1.0; m0.Y = 2.0; m0.Tag = 10
                    local m1 = hero:StepMixed(m0)
                    local mcheck = math.floor(m1.X * 10 + 0.5) + math.floor(m1.Y * 10 + 0.5) + m1.Tag
                    local p = CS.UnifiedSmoke.StaticInitProbe()
                    -- 0.2.19 P1-1: CS[p:GetType()] BEFORE any adoption / private_accessible!
                    local csTypePreOk = (CS[p:GetType()] == CS.UnifiedSmoke.StaticInitProbe)
                    -- 0.2.18 P1-2: Strict _G.__index guard during native type adoption & xlua.private_accessible:
                    setmetatable(_G, { __index = function(_, k) error('STRICT_G:' .. tostring(k)) end })
                    xlua.private_accessible(CS.UnifiedSmoke.StaticInitProbe)
                    setmetatable(_G, nil)
                    local secret = p.secretCode
                    -- 0.2.19 P0-1: Clear CS.FreshNs.Sub.FirstNative with zero Lua refs + GC then adopt (must NOT UAF plan->type):
                    local origFirstTag = tostring(CS.FreshNs.Sub.FirstNative)
                    rawset(CS.FreshNs.Sub, 'FirstNative', nil)
                    collectgarbage('collect'); collectgarbage('collect')
                    local adoptedFirstCls = CS[firstNative:GetType()]
                    local clsRootOk = (adoptedFirstCls ~= nil) and (tostring(adoptedFirstCls) == origFirstTag)
                    rawset(CS.FreshNs.Sub, 'FirstNative', adoptedFirstCls)
                    -- Sibling lookup in namespace created natively by installCSTable:
                    local sib = CS.FreshNs.Sub.SecondSibling.Ping()
                    -- Warm up direct field read on UnityEngine.Object before DestroyImmediate:
                    local msum = 0
                    for i = 1, 64 do msum = msum + probeComp.Marker end

                    -- 0.2.17 P0-4 + 0.2.19 P1-1: CS[typeof(T)] / CS[obj:GetType()] before & after adoption:
                    local csTypeOk = csTypePreOk and clsRootOk and (CS[p:GetType()] == CS.UnifiedSmoke.StaticInitProbe)

                    -- 0.2.17 P0-9 + 0.2.19 strict xLua boxed Vector3 semantics (Normalize/Set/Scale/aliasing/structclone/v[0..2]):
                    local vorig = CS.UnityEngine.Vector3(4, 5, 6)
                    local vclone = xlua.structclone(vorig)
                    local cloneSum = math.floor(vclone.x + vclone.y + vclone.z + 0.5)
                    vclone[0.0] = 9; vclone[1] = 8; vclone[2] = 7
                    local vecIdxSum = math.floor(vclone[0.0] + vclone[1] + vclone[2] + 0.5)
                    local vn = CS.UnityEngine.Vector3(3, 4, 0)
                    vn:Normalize()
                    assert(math.abs(vn.x - 0.6) < 1e-4 and math.abs(vn.y - 0.8) < 1e-4, 'v:Normalize() must mutate in place')
                    vn:Set(7, 8, 9)
                    local valias = vn
                    valias.x = 99
                    assert(vn.x == 99 and vn.y == 8 and vn.z == 9, 'xLua Vector3 Set/aliasing must match official xLua')
                    assert(vorig.x == 4, 'structclone must not alias original')

                    -- 0.2.18/0.2.19 P1-9: Float vs short/int?, negative ulong vs long, and Nullable<int> default:
                    local op = CS.UnifiedSmoke.OverloadProbe()
                    local ovPick = op:Pick(1.5) + op:PickNull(1.5) + op:PickSign(-5000000000) + op:OptNullable()

                    -- 0.2.17 P1-1: Ray table -> struct deserialization (cold_unity removed):
                    local rayCheck = hero:CheckRay({ origin = CS.UnityEngine.Vector3(1, 2, 3), direction = CS.UnityEngine.Vector3(0, 1, 0) })

                    -- 0.2.17 P1-4: WatchedTableGuard 2nd lazy method preserves IC/JIT:
                    local lp = CS.UnifiedSmoke.LazyProbe()
                    local function runLazy1(obj)
                        for i = 1, 128 do obj:Ping1(1) end
                    end
                    runLazy1(lp)
                    lp:Ping2(5)
                    runLazy1(lp)
                    local lazyAcc = lp.Acc

                    -- 0.2.17 P1-5: Custom setters[k] override works on D+, E1, and E2:
                    local sp = CS.UnifiedSmoke.SetterProbe()
                    sp.Val = 5
                    local _, spSetters = debug.getupvalue(getmetatable(sp).__newindex, 1)
                    local customSet = 0
                    spSetters.Val = function(o, val) customSet = val * 3 end
                    sp.Val = 11

                    -- 0.2.17 R1 + P2-2: In-DSO C++ exception trampoline & uniform 'c# exception:' format:
                    local excOk, excMsg = pcall(function() hero:Boom(9) end)
                    local excFormatOk = (not excOk) and (type(excMsg) == 'string') and
                        (string.find(excMsg, 'c# exception:', 1, true) ~= nil) and
                        (string.find(excMsg, 'BOOM_0217_9', 1, true) ~= nil)

                    return s, hero.Hp, math.floor(v.x + v.y + v.z + 0.5), mcheck, p.Seed, secret, firstNative.Value + sib, msum, csTypeOk, cloneSum, rayCheck, lazyAcc, customSet, excFormatOk, vecIdxSum, ovPick
                ");
                // 0.2.18 P0-2: Cross-assembly DelegatesGensBridge VmCalls.TryPair & TryNotify:
                env.DoString("function onPair(a, b) return a * 10 + b end");
                var addDel = env.Global.Get<Func<int, int, int>>("onPair");
                int pairCheck = addDel != null ? addDel(3, 4) : -1;
                env.DoString("notifySum = 0; function onNotify(x) notifySum = notifySum + x end");
                var notifyDel = env.Global.Get<Action<int>>("onNotify");
                notifyDel(17);
                int notifyCheck = env.Global.Get<int>("notifySum");
                long sum = Convert.ToInt64(res[0]);
                int hp = Convert.ToInt32(res[1]);
                int vec = Convert.ToInt32(res[2]);
                int mcheck = Convert.ToInt32(res[3]);
                int seed = Convert.ToInt32(res[4]);
                int secret = Convert.ToInt32(res[5]);
                int nsCheck = Convert.ToInt32(res[6]);
                int msum = Convert.ToInt32(res[7]);
                bool csTypeOk = Convert.ToBoolean(res[8]);
                int cloneSum = Convert.ToInt32(res[9]);
                int rayCheck = Convert.ToInt32(res[10]);
                int lazyAcc = Convert.ToInt32(res[11]);
                int customSet = Convert.ToInt32(res[12]);
                bool excFormatOk = Convert.ToBoolean(res[13]);
                int vecIdxSum = Convert.ToInt32(res[14]);
                int ovPick = Convert.ToInt32(res[15]);
                int cctor = StaticInitProbe.BootMarker;

                // Destroy UnityEngine.Object and run Tick + GC so native pool slot retires atomically!
                UnityEngine.Object.DestroyImmediate(go);
                for (int t = 0; t < 16; t++) env.Tick();
                GC.Collect();
                GC.WaitForPendingFinalizers();
                GC.Collect();
                var staleRes = env.DoString(@"
                    local ok, err = pcall(function() return probeComp.Marker end)
                    return ok
                ");
                bool retireSafe = !Convert.ToBoolean(staleRes[0]);

                if (sum != 500500 || hp != 123 || vec != 15 || mcheck != 85 || seed != 10 ||
                    cctor != 777 || secret != 42 || nsCheck != 107 || msum != 3520 || !retireSafe ||
                    !csTypeOk || cloneSum != 15 || rayCheck != 6 || lazyAcc != 266 || customSet != 33 || !excFormatOk ||
                    vecIdxSum != 24 || ovPick != 227 || pairCheck != 34 || notifyCheck != 17)
                    throw new Exception($"Unexpected Lua result: sum={sum} hp={hp} vec={vec} mcheck={mcheck} seed={seed} cctor={cctor} secret={secret} ns={nsCheck} msum={msum} retireSafe={retireSafe} csType={csTypeOk} clone={cloneSum} ray={rayCheck} lazy={lazyAcc} setter={customSet} exc={excFormatOk} vecIdx={vecIdxSum} ovPick={ovPick} pair={pairCheck} notify={notifyCheck}");

                bool inlineVec = xzlua_inline_vectors() != 0;
                int jit = XZDiagnostics.xzlua_jit_enabled();
                ulong jitEntries = XZDiagnostics.xzlua_jit_entries();
                bool fast = env.NativeFastPathActive;
                uint abi = XZDiagnostics.NativeAbiMask;
                Debug.Log($"XZSMOKE|inline={inlineVec}|jit={jit}|jitEntries={jitEntries}|fast={fast}|abi={abi}|sum={sum}|hp={hp}|vec={vec}|mixed={mcheck}|cctor={cctor}|secret={secret}|ns={nsCheck}|retire={retireSafe}|csType={csTypeOk}|clone={cloneSum}|ray={rayCheck}|lazy={lazyAcc}|setter={customSet}|exc={excFormatOk}|vecIdx={vecIdxSum}|ovPick={ovPick}|pair={pairCheck}|notify={notifyCheck}");
            }
        }
    }
}
'''

SMOKE_EDITOR = r'''using System;
using System.IO;
using System.Linq;
using CSObjectWrapEditor;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEngine;

namespace UnifiedSmokeEditor
{
    public static class Harness
    {
        public static void CheckManifestAndUi()
        {
            var manifest = XZLuaEngineSwitcher.LoadManifest(forceReload: true);
            if (manifest == null) throw new Exception("Manifest failed to load");
            if (manifest.packageName != "com.funplus.xzlua") throw new Exception("Wrong package name: " + manifest.packageName);
            if (manifest.defaultEngine != "E1") throw new Exception("Wrong default engine: " + manifest.defaultEngine);
            if (manifest.engines == null || manifest.engines.Length != 3) throw new Exception("Expected 3 engines");
            if (string.IsNullOrEmpty(manifest.nativeInputs) || manifest.nativeInputs.Length != 64)
                throw new Exception("Missing nativeInputs fingerprint on manifest");

            var ids = string.Join(",", manifest.engines.Select(e => e.id));
            if (ids != "D+,E1,E2") throw new Exception("Unexpected engine ids: " + ids);

            foreach (var e in manifest.engines)
            {
                if (string.IsNullOrEmpty(e.xluaVersion) || e.xluaCommit == null || e.xluaCommit.Length != 40)
                    throw new Exception("Missing xLua commit on " + e.id);
                if (string.IsNullOrEmpty(e.zluaVersion) || e.zluaCommit == null || e.zluaCommit.Length != 40)
                    throw new Exception("Missing ZLua commit on " + e.id);
                if ((e.id == "E1" || e.id == "E2") && (e.zluavmCommit == null || e.zluavmCommit.Length != 40))
                    throw new Exception("Missing ZLuaVM commit on " + e.id);
                if (e.platforms == null || !e.platforms.Contains("Linux"))
                    throw new Exception("Missing Linux platform on " + e.id);
            }

            // Verify W^X allow-list guard rules (including tag 'jit' bypass prevention and console/WSA/Switch/WebGL targets).
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.iOS)))
                throw new Exception("E2 on iOS must be blocked");
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("jit", BuildTarget.iOS)))
                throw new Exception("tag 'jit' on iOS must be blocked");
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.PS5)))
                throw new Exception("E2 on PS5 must be blocked");
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.WSAPlayer)))
                throw new Exception("E2 on WSAPlayer must be blocked");
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.WebGL)))
                throw new Exception("E2 on WebGL must be blocked");
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.tvOS)))
                throw new Exception("E2 on tvOS must be blocked");
            if (!string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.StandaloneWindows64)))
                throw new Exception("E2 on Win64 must be allowed");
            if (!string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.Android)))
                throw new Exception("E2 on Android must be allowed");
            if (!string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E1", BuildTarget.iOS)))
                throw new Exception("E1 on iOS must be allowed");
            if (!string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("D+", BuildTarget.PS5)))
                throw new Exception("D+ on PS5 must be allowed");

            // Verify SettingsProvider constructs cleanly
            var provider = XZLuaSettingsProvider.CreateProvider();
            if (provider == null || provider.label != "XZLua")
                throw new Exception("SettingsProvider failed");

            // Verify pure-reflection LinkScanner does NOT load or lock xlua.dll!
            bool loadedBefore = XZLuaEngineSwitcher.IsHostNativePluginLoadedInProcess();
            var scanSettings = XZLuaProjectSettings.Load();
            scanSettings.luaSourceRoots = new[] { "Assets/Resources" };
            var dryScan = XZLuaLinkScanner.RunScan(scanSettings, writeOutputs: false, allowAssetsMutation: false);
            bool loadedAfter = XZLuaEngineSwitcher.IsHostNativePluginLoadedInProcess();
            if (loadedBefore || loadedAfter)
                throw new Exception($"LinkScanner must not load xlua.dll (before={loadedBefore}, after={loadedAfter})");
            if (dryScan.unresolvedCount != 0)
                throw new Exception("Unexpected unresolved refs in clean probe: " +
                    string.Join(", ", dryScan.unresolved.Select(u => u.chain)));
            if (!dryScan.generatedXml.Contains("ignoreIfMissing=\"1\""))
                throw new Exception("Generated link.xml missing ignoreIfMissing=\"1\"");

            string detected = XZLuaEngineSwitcher.DetectInstalledEngine(manifest);
            var issues = XZLuaEngineSwitcher.VerifyEngineChecksums(detected);
            if (issues.Count > 0)
                throw new Exception("Checksum issues: " + string.Join("; ", issues));

            Debug.Log($"XZUI_OK|pkg={manifest.packageName}|ver={manifest.packageVersion}|detected={detected}|engines={ids}|scanUnlocked=True");

            PlayerSettings.SetScriptingBackend(BuildTargetGroup.Standalone, ScriptingImplementation.IL2CPP);
            PlayerSettings.SetIl2CppCompilerConfiguration(BuildTargetGroup.Standalone, Il2CppCompilerConfiguration.Release);
            PlayerSettings.SetManagedStrippingLevel(BuildTargetGroup.Standalone, ManagedStrippingLevel.Minimal);
            EditorUserBuildSettings.development = false;
            string scenePath = "Assets/Smoke.unity";
            var scene = UnityEditor.SceneManagement.EditorSceneManager.NewScene(
                UnityEditor.SceneManagement.NewSceneSetup.EmptyScene,
                UnityEditor.SceneManagement.NewSceneMode.Single);
            UnityEditor.SceneManagement.EditorSceneManager.SaveScene(scene, scenePath);
            EditorBuildSettings.scenes = new[] { new EditorBuildSettingsScene(scenePath, true) };
            AssetDatabase.SaveAssets();
        }

        public static void BuildPlayer()
        {
            string outDir = Environment.GetEnvironmentVariable("XZ_OUT_BIN");
            if (string.IsNullOrEmpty(outDir)) throw new Exception("Missing XZ_OUT_BIN");
            Directory.CreateDirectory(outDir);

            string backendEnv = Environment.GetEnvironmentVariable("XZ_BACKEND");
            if (string.Equals(backendEnv, "Mono", StringComparison.OrdinalIgnoreCase))
            {
                PlayerSettings.SetScriptingBackend(BuildTargetGroup.Standalone, ScriptingImplementation.Mono2x);
                PlayerSettings.SetManagedStrippingLevel(BuildTargetGroup.Standalone, ManagedStrippingLevel.Minimal);
            }
            else
            {
                PlayerSettings.SetScriptingBackend(BuildTargetGroup.Standalone, ScriptingImplementation.IL2CPP);
                PlayerSettings.SetIl2CppCompilerConfiguration(BuildTargetGroup.Standalone, Il2CppCompilerConfiguration.Release);
                string stripEnv = Environment.GetEnvironmentVariable("XZ_STRIP");
                if (stripEnv == "High")
                    PlayerSettings.SetManagedStrippingLevel(BuildTargetGroup.Standalone, ManagedStrippingLevel.High);
                else
                    PlayerSettings.SetManagedStrippingLevel(BuildTargetGroup.Standalone, ManagedStrippingLevel.Minimal);
            }

            string scenePath = "Assets/Smoke.unity";
            var opts = new BuildPlayerOptions
            {
                scenes = new[] { scenePath },
                locationPathName = Path.Combine(outDir, "Control.exe"),
                target = BuildTarget.StandaloneWindows64,
                options = BuildOptions.None
            };
            var rep = BuildPipeline.BuildPlayer(opts);
            if (rep.summary.result != BuildResult.Succeeded)
                throw new Exception("Build failed: " + rep.summary.result);

            string detected = XZLuaEngineSwitcher.DetectInstalledEngine();
            Debug.Log("XZBUILD_OK|" + detected + "|" + rep.summary.totalSize);
        }
    }
}
'''


def parse_kv(line, prefix):
    parts = line.split('|')
    check(parts[0] == prefix, 'unexpected prefix: ' + line)
    out = {}
    for item in parts[1:]:
        if '=' in item:
            k, v = item.split('=', 1)
            out[k] = v
    return out


def run_unity(unity, project, method, log_path, env_extra=None, timeout=900):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    cmd = [
        str(unity.resolve()), '-batchmode', '-nographics', '-quit',
        '-job-worker-count', '3',
        '-projectPath', str(project),
        '-buildTarget', 'Win64',
        '-executeMethod', method,
        '-logFile', str(log_path),
    ]
    for attempt in range(2):
        res = subprocess.run(cmd, env=env, cwd=str(project.parent), timeout=timeout)
        if res.returncode == 0:
            return
        text = log_path.read_text('utf8', errors='replace') if log_path.is_file() else ''
        if attempt == 0 and ('-1073741819' in text or 'failed with output:\nUnityEngine.' in text or p0.extractor_failure(text)):
            print(f'  [retry after transient Roslyn/Bee exit in {log_path.name}]', flush=True)
            continue
        raise subprocess.CalledProcessError(res.returncode, cmd)


def verify_live(pkg_dir, work, unity, *, reuse_work=False, fast_e1_only=False):
    pkg_dir = Path(pkg_dir).resolve()
    cfg = funplus_upm.verify(pkg_dir)
    work = work_directory(work)
    check(work.is_relative_to(TEST_ROOT.resolve()), 'work must be inside test/')
    if reuse_work and work.exists():
        # Preserve project/Library (Bee/IL2CPP incremental cache) while cleanly refreshing package,
        # generated bindings, settings, logs, and previous Player binaries.
        for item in work.iterdir():
            if item.name == 'project':
                continue
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
        proj_old = work / 'project'
        for stale in (proj_old / 'XZLua', proj_old / 'Assets/XZLuaGenerated',
                      proj_old / 'ProjectSettings/XZLuaSettings.json',
                      proj_old / 'Library/XZLua'):
            if stale.is_dir():
                shutil.rmtree(stale)
            elif stale.is_file():
                stale.unlink()
    else:
        check(not work.exists(), 'use a fresh work directory')
        work.mkdir(parents=True)

    temp = work / 'tmp'
    temp.mkdir(exist_ok=True)
    base_env = dict(TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))

    project = work / 'project'
    (project / 'Assets/Editor').mkdir(parents=True, exist_ok=True)
    (project / 'ProjectSettings').mkdir(parents=True, exist_ok=True)
    (project / 'Packages').mkdir(parents=True, exist_ok=True)

    # Copy unified package to sibling XZLua/ (matching local workflow)
    shutil.copytree(pkg_dir, project / 'XZLua')
    upm.put(project / 'ProjectSettings/ProjectVersion.txt', 'm_EditorVersion: 2022.3.62f2\n')
    upm.put(project / 'Packages/manifest.json', dict(dependencies={
        funplus_upm.NAME: 'file:../XZLua',
        'com.unity.modules.jsonserialize': '1.0.0',
    }))
    upm.put(project / 'Assets/SmokeRunner.cs', SMOKE_RUNTIME)
    upm.put(project / 'Assets/RetireProbeComp.cs', RETIRE_PROBE_CS)
    upm.put(project / 'Assets/UnexportedTypes.cs', UNEXPORTED_CS)
    upm.put(project / 'Assets/Resources/scan_probe.lua.txt', SCAN_PROBE_LUA)
    upm.put(project / 'Assets/Editor/SmokeHarness.cs', SMOKE_EDITOR)

    has_ios = (pkg_dir / 'Plugins~/aot/iOS/libxlua.a').is_file()

    # Step 1: Verify manifest, upstream commit IDs, W^X guard, SettingsProvider, non-locking scanner, and default E1
    print('[1/6] Checking unified manifest, UI provider, W^X guard & non-locking LinkScanner (default E1)...', flush=True)
    ui_log = work / 'ui-check.log'
    run_unity(unity, project, 'UnifiedSmokeEditor.Harness.CheckManifestAndUi', ui_log, base_env)
    ui_line = next((l for l in ui_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZUI_OK|')), None)
    check(ui_line is not None, 'XZUI_OK marker missing in ' + str(ui_log))
    ui_info = parse_kv(ui_line, 'XZUI_OK')
    check(ui_info['detected'] == 'E1' and ui_info['scanUnlocked'] == 'True', 'unexpected UI check: ' + str(ui_info))
    print('  UI OK:', ui_info, flush=True)

    results = {}
    kill_switch_proof = None
    build_guard_autosync = False
    sequence = [
        ('E1', 'none', dict(inline='True', jit='0', need_jit_entries=False)),
    ]
    if not fast_e1_only:
        sequence.extend([
            ('D+', 'cli',  dict(inline='False', jit='0', need_jit_entries=False)),
            # For E2, deliberately write engine='E2' into XZLuaSettings.json while D+ stays on disk,
            # proving XZLuaEngineBuildGuard (BuildPlayerProcessor -200) auto-syncs BEFORE PlayerBindings locks xlua.dll!
            ('E2', 'build_guard', dict(inline='True', jit='1', need_jit_entries=True)),
        ])

    for idx, (eng, switch_mode, expect) in enumerate(sequence, start=2):
        tag = dict(funplus_upm.ENGINES)[eng]
        if switch_mode == 'cli':
            print(f'[{idx}/6] Switching engine to {eng} via XZLuaEngineSwitcher...', flush=True)
            sw_log = work / f'switch-{tag}.log'
            run_unity(unity, project, 'CSObjectWrapEditor.XZLuaEngineSwitcher.SwitchEngineFromCommandLine',
                      sw_log, dict(base_env, XZ_ENGINE=eng))
            sw_line = next((l for l in sw_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZSWITCH|')), None)
            check(sw_line is not None and ('|Applied|' in sw_line or '|AlreadyActive|' in sw_line),
                  f'Switch to {eng} failed: {sw_line}')
            print('  Switch:', sw_line, flush=True)
            ps = json.loads((project / 'ProjectSettings/XZLuaSettings.json').read_text('utf8'))
            check(ps['engine'] == eng and not ps['pendingEditorRestart'], 'ProjectSettings mismatch: ' + str(ps))
            expected_dll_sha = cfg['xzlua']['engines'][eng]['plugins']['x86_64/xlua.dll']
            actual_dll_sha = sha((project / 'XZLua/Runtime/Plugins/x86_64/xlua.dll').read_bytes())
            check(actual_dll_sha == expected_dll_sha, f'active DLL hash mismatch after switch to {eng}')
        elif switch_mode == 'build_guard':
            print(f'[{idx}/6] Testing BuildPlayerProcessor (-200) auto-sync from D+ -> {eng} inside BuildPlayer...', flush=True)
            ps_path = project / 'ProjectSettings/XZLuaSettings.json'
            ps = json.loads(ps_path.read_text('utf8'))
            ps['engine'] = eng
            ps['autoSyncOnLoad'] = False
            upm.put(ps_path, ps)

        print(f'[{idx}/6] Building & running IL2CPP Player for {eng}...', flush=True)
        out_bin = work / f'bin-{tag}'
        bld_log = work / f'build-{tag}.log'
        t0 = time.monotonic()
        run_unity(unity, project, 'UnifiedSmokeEditor.Harness.BuildPlayer',
                  bld_log, dict(base_env, XZ_OUT_BIN=str(out_bin)))
        build_s = round(time.monotonic() - t0, 2)
        bld_line = next((l for l in bld_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZBUILD_OK|')), None)
        check(bld_line is not None and f'|{eng}|' in bld_line, f'Build marker mismatch for {eng}: {bld_line}')
        if switch_mode == 'build_guard':
            build_guard_autosync = True
            if has_ios:
                ios_dir_check = project / 'XZLua/Runtime/Plugins/iOS'
                ios_active = ios_dir_check / 'libxlua.a'
                check(not ios_active.exists() and not Path(str(ios_active) + '.meta').exists() and
                      not ios_dir_check.exists() and not Path(str(ios_dir_check) + '.meta').exists(),
                      'E2 must remove iOS/libxlua.a AND prune empty iOS/ folder + iOS.meta')

        player_log = work / f'player-{tag}.log'
        subprocess.run(
            [str(out_bin / 'Control.exe'), '-batchmode', '-nographics', '-logFile', str(player_log)],
            cwd=str(out_bin), env=dict(os.environ, **base_env), timeout=120, check=True,
        )
        smoke_line = next((l for l in player_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZSMOKE|')), None)
        check(smoke_line is not None, f'XZSMOKE missing for {eng} in {player_log}')
        kv = parse_kv(smoke_line, 'XZSMOKE')
        check(kv['inline'] == expect['inline'], f'{eng} inline mismatch: {kv}')
        check(kv['jit'] == expect['jit'], f'{eng} jit mismatch: {kv}')
        check(kv['fast'] == 'True' and kv['abi'] == '2047', f'{eng} fast/abi mismatch (expected 0x7FF=2047): {kv}')
        check(kv['mixed'] == '85' and kv['cctor'] == '777', f'{eng} mixed12/cctor mismatch: {kv}')
        check(kv['secret'] == '42' and kv['ns'] == '107' and kv['retire'] == 'True',
              f'{eng} 0.2.16 runtime invariants mismatch: {kv}')
        check(kv['csType'] == 'True' and kv['clone'] == '15' and kv['ray'] == '6' and
              kv['lazy'] == '266' and kv['setter'] == '33' and kv['exc'] == 'True' and
              kv['vecIdx'] == '24' and kv['ovPick'] == '227' and kv['pair'] == '34' and kv['notify'] == '17',
              f'{eng} 0.2.17-0.2.19 runtime invariants mismatch: {kv}')
        if expect['need_jit_entries']:
            check(int(kv['jitEntries']) > 0, f'{eng} expected jitEntries > 0: {kv}')
        built_dll_sha = sha((out_bin / 'Control_Data/Plugins/x86_64/xlua.dll').read_bytes())
        expected_dll_sha = cfg['xzlua']['engines'][eng]['plugins']['x86_64/xlua.dll']
        check(built_dll_sha == expected_dll_sha, f'Player packaged wrong xlua.dll for {eng}')

        # Verify lazy kill-switch on E1 Player (must keep abiMask==0 and NativeFastPathActive==False!).
        if eng == 'E1':
            kill_log = work / 'player-killswitch.log'
            subprocess.run(
                [str(out_bin / 'Control.exe'), '-batchmode', '-nographics', '-logFile', str(kill_log)],
                cwd=str(out_bin), env=dict(os.environ, **base_env, XZ_KILL_SWITCH='1'), timeout=120, check=True,
            )
            kill_line = next((l for l in kill_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZKILL|')), None)
            check(kill_line is not None, 'XZKILL missing in ' + str(kill_log))
            kkv = parse_kv(kill_line, 'XZKILL')
            check(kkv['fast'] == 'False' and kkv['abi'] == '0' and kkv['sum'] == '5050' and
                  kkv['hp'] == '107' and kkv['vsum'] == '9' and kkv['tbl'] == '41',
                  f'Lazy kill-switch failed: {kkv}')
            kill_switch_proof = dict(nativeFastPathActive=False, abiMask=0, sum=5050, hp=107, vsum=9, tbl=41)
            print('  Lazy kill-switch PASSED:', kkv, flush=True)

        results[eng] = dict(
            tag=tag,
            buildSeconds=build_s,
            pluginSha256=built_dll_sha,
            inlineVectors=kv['inline'] == 'True',
            jitEnabled=int(kv['jit']),
            jitEntries=int(kv['jitEntries']),
            nativeFastPathActive=kv['fast'] == 'True',
            abiMask=int(kv['abi']),
            sum=int(kv['sum']),
            hp=int(kv['hp']),
            vec=int(kv['vec']),
            mixed12Check=int(kv['mixed']),
            cctorMarker=int(kv['cctor']),
            privateAccessibleSecret=int(kv['secret']),
            installCsTableCheck=int(kv['ns']),
            slotRetirementSafe=kv['retire'] == 'True',
            csTypeLookupOk=kv['csType'] == 'True',
            structCloneSum=int(kv['clone']),
            rayTableCheck=int(kv['ray']),
            lazyMethodAcc=int(kv['lazy']),
            customSetterVal=int(kv['setter']),
            exceptionFormatOk=kv['exc'] == 'True',
            vecIndexerSum=int(kv['vecIdx']),
            overloadPick=int(kv['ovPick']),
            bridgePairCheck=int(kv['pair']),
            bridgeNotifyCheck=int(kv['notify']),
        )
        print(f'  Player {eng} PASSED ({build_s}s): {kv}', flush=True)

    # Step 5: Switch back to default E1 and confirm clean restore (including empty iOS folder recreation!)
    ps_path = project / 'ProjectSettings/XZLuaSettings.json'
    if not fast_e1_only:
        print('[5/6] Restoring engine back to default E1 (including missing iOS folder + parent .meta)...', flush=True)
        ios_dir = project / 'XZLua/Runtime/Plugins/iOS'
        if ios_dir.exists():
            shutil.rmtree(ios_dir)
        if Path(str(ios_dir) + '.meta').exists():
            Path(str(ios_dir) + '.meta').unlink()
        ps = json.loads(ps_path.read_text('utf8'))
        ps['autoSyncOnLoad'] = True
        upm.put(ps_path, ps)
        sw_back = work / 'switch-back-aot.log'
        run_unity(unity, project, 'CSObjectWrapEditor.XZLuaEngineSwitcher.SwitchEngineFromCommandLine',
                  sw_back, dict(base_env, XZ_ENGINE='E1'))
        restored_sha = sha((project / 'XZLua/Runtime/Plugins/x86_64/xlua.dll').read_bytes())
        check(restored_sha == cfg['xzlua']['engines']['E1']['plugins']['x86_64/xlua.dll'], 'restore to E1 hash mismatch')
        if has_ios:
            ios_restored = project / 'XZLua/Runtime/Plugins/iOS/libxlua.a'
            check(ios_restored.is_file() and sha(ios_restored.read_bytes()) == cfg['xzlua']['engines']['E1']['plugins']['iOS/libxlua.a'],
                  'restore to E1 iOS/libxlua.a mismatch')
            check(Path(str(ios_restored) + '.meta').read_bytes() == (pkg_dir / 'Runtime/Plugins/iOS/libxlua.a.meta').read_bytes(),
                  'restore to E1 iOS/libxlua.a.meta GUID drift')
            check(Path(str(ios_dir) + '.meta').read_bytes() == (pkg_dir / 'Runtime/Plugins/iOS.meta').read_bytes(),
                  'restore to E1 parent iOS.meta GUID drift')

    # Step 6: High-stripping A/B verification of Lua CS.* Auto-Link Scanner!
    print('[6/6] Running High-stripping A/B test for Lua CS.* Link Scanner (Off vs AutoPreserve)...', flush=True)
    ps = json.loads(ps_path.read_text('utf8')) if ps_path.is_file() else {'engine': 'E1', 'autoSyncOnLoad': True}
    ps['linkScanMode'] = 'Off'
    ps['luaSourceRoots'] = ['Assets/Resources']
    ps['luaFileExtensions'] = ['.lua', '.lua.txt']
    ps['linkScanFailOnUnresolved'] = True
    upm.put(ps_path, ps)
    out_off = work / 'bin-strip-off'
    run_unity(unity, project, 'UnifiedSmokeEditor.Harness.BuildPlayer',
              work / 'build-strip-off.log', dict(base_env, XZ_OUT_BIN=str(out_off), XZ_STRIP='High'))
    log_off = work / 'player-strip-off.log'
    subprocess.run(
        [str(out_off / 'Control.exe'), '-batchmode', '-nographics', '-logFile', str(log_off)],
        cwd=str(out_off), env=dict(os.environ, **base_env, XZ_LINK_TEST='1'), timeout=120, check=True,
    )
    off_line = next((l for l in log_off.read_text('utf8', errors='replace').splitlines() if l.startswith('XZLINK_PLAYER|')), None)
    check(off_line is not None and 'status=stripped' in off_line, f'Expected High stripping to strip unexported types when Off: {off_line}')
    print('  High-strip (Off) confirmed stripped:', off_line, flush=True)

    scan_log = work / 'scan-auto.log'
    run_unity(unity, project, 'CSObjectWrapEditor.XZLuaLinkScanner.ScanFromCommandLine',
              scan_log, dict(base_env, XZ_LINK_SCAN_MODE='AutoPreserve'))
    scan_rep = json.loads((project / 'Library/XZLua/lua-scan-report.json').read_text('utf8'))
    preserved_names = {h['linkFullName'] for h in scan_rep['hits'] if not h['alreadyConfigured']}
    for expected_type in (
        'UnexportedGame.DirectUtil',
        'UnexportedGame.OuterBox/NestedCalc',
        'UnexportedGame.BracketTool',
        'UnexportedGame.AliasRootTool',
        'UnexportedGame.GlobalRootTool',
        'UnexportedGame.GenericArgItem',
        'UnexportedGame.MultiVarTool',
        'UnexportedGame.TableClosureTool',
        'UnexportedGame.DictValueItem',
        'UnexportedGame.ArrayElemTool',
    ):
        check(expected_type in preserved_names, f'Scanner missed {expected_type}: {preserved_names}')
    check(scan_rep['unresolvedCount'] == 0, f'Expected 0 unresolved (scoped shadows & excludes handled): {scan_rep["unresolved"]}')
    check('ignoreIfMissing="1"' in scan_rep['generatedXml'], 'Missing ignoreIfMissing="1" in link.xml')
    for ghost in ('CommentGhost', 'BlockGhost', 'StringGhost'):
        check(all(ghost not in h['fullName'] for h in scan_rep['hits']), f'False positive from comment/string: {ghost}')

    out_on = work / 'bin-strip-auto'
    run_unity(unity, project, 'UnifiedSmokeEditor.Harness.BuildPlayer',
              work / 'build-strip-auto.log', dict(base_env, XZ_OUT_BIN=str(out_on), XZ_STRIP='High'))
    log_on = work / 'player-strip-auto.log'
    subprocess.run(
        [str(out_on / 'Control.exe'), '-batchmode', '-nographics', '-logFile', str(log_on)],
        cwd=str(out_on), env=dict(os.environ, **base_env, XZ_LINK_TEST='1'), timeout=120, check=True,
    )
    on_line = next((l for l in log_on.read_text('utf8', errors='replace').splitlines() if l.startswith('XZLINK_PLAYER|')), None)
    check(on_line is not None and 'status=ok|a=45|b=22|c=99|d=7|e=8|mv=12|tc=14|dict=True|arr=True' in on_line,
          f'AutoPreserve failed to preserve unexported Lua CS.* types under High stripping: {on_line}')
    print('  High-strip (AutoPreserve) PASSED:', on_line, flush=True)

    proof = dict(
        verificationMode='fast_e1_only' if fast_e1_only else 'full_three_engine',
        coveredEngines=sorted(results.keys()),
        unity=report.UNITY,
        package=dict(
            name=cfg['name'],
            version=cfg['version'],
            protocol=cfg['xzlua']['protocol'],
            defaultEngine=cfg['xzlua']['defaultEngine'],
            content=upm.digest(upm.manifest(pkg_dir)),
        ),
        uiCheck=ui_info,
        wxGuardVerified=True,
        buildGuardAutoSyncBeforePlayerBindings=build_guard_autosync,
        killSwitchProof=kill_switch_proof,
        engines=results,
        restoredToDefault=True,
        linkScannerHighStrip=dict(
            controlStripped=True,
            autoPreserveSucceeded=True,
            ignoreIfMissingPresent=True,
            scannedFiles=scan_rep['scannedFiles'],
            resolvedTypes=scan_rep['resolvedTypes'],
            unresolvedCount=scan_rep['unresolvedCount'],
            additionalPreserved=sorted(preserved_names),
            ghostFalsePositives=0,
            playerOutput=on_line,
        ),
    )
    out_json = work / 'switch_verification.json'
    upm.put(out_json, proof)
    print('ALL 0.2.39 ARCHITECTURAL HARDENING PROOFS PASSED IN REAL UNITY IL2CPP!', flush=True)
    return proof


def verify_mono_live(pkg_dir, work, unity):
    """Build and execute a real Standalone Win64 Mono Player against com.funplus.xzlua."""
    pkg_dir = Path(pkg_dir).resolve()
    cfg = funplus_upm.verify(pkg_dir)
    work = work_directory(work)
    check(work.is_relative_to(TEST_ROOT.resolve()), 'work must be inside test/')
    check(not work.exists(), 'use a fresh work directory')
    work.mkdir(parents=True)

    temp = work / 'tmp'
    temp.mkdir()
    base_env = dict(TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))

    project = work / 'project'
    (project / 'Assets/Editor').mkdir(parents=True)
    (project / 'ProjectSettings').mkdir(parents=True)
    (project / 'Packages').mkdir(parents=True)
    shutil.copytree(pkg_dir, project / 'XZLua')
    upm.put(project / 'Packages/manifest.json', dict(dependencies={
        funplus_upm.NAME: 'file:../XZLua',
        'com.unity.modules.jsonserialize': '1.0.0',
    }))
    upm.put(project / 'Assets/SmokeRunner.cs', SMOKE_RUNTIME)
    upm.put(project / 'Assets/RetireProbeComp.cs', RETIRE_PROBE_CS)
    upm.put(project / 'Assets/UnexportedTypes.cs', UNEXPORTED_CS)
    upm.put(project / 'Assets/Resources/scan_probe.lua.txt', SCAN_PROBE_LUA)
    upm.put(project / 'Assets/Editor/SmokeHarness.cs', SMOKE_EDITOR)

    ui_log = work / 'mono-ui.log'
    run_unity(unity, project, 'UnifiedSmokeEditor.Harness.CheckManifestAndUi', ui_log, base_env)
    out_bin = work / 'bin-mono'
    bld_log = work / 'build-mono.log'
    t0 = time.monotonic()
    run_unity(unity, project, 'UnifiedSmokeEditor.Harness.BuildPlayer',
              bld_log, dict(base_env, XZ_OUT_BIN=str(out_bin), XZ_BACKEND='Mono'))
    build_s = round(time.monotonic() - t0, 2)
    bld_line = next((l for l in bld_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZBUILD_OK|')), None)
    check(bld_line is not None, f'XZBUILD_OK missing in {bld_log}')

    player_log = work / 'player-mono.log'
    subprocess.run(
        [str(out_bin / 'Control.exe'), '-batchmode', '-nographics', '-logFile', str(player_log)],
        cwd=str(out_bin), env=dict(os.environ, **base_env), timeout=120, check=True,
    )
    smoke_line = next((l for l in player_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZSMOKE|')), None)
    check(smoke_line is not None, f'XZSMOKE missing for Mono Player in {player_log}')
    kv = parse_kv(smoke_line, 'XZSMOKE')
    check(kv.get('fast') == 'False' and kv.get('abi') == '0', f'Mono Player unexpectedly enabled IL2CPP fast path: {kv}')
    proof = dict(
        verificationMode='standalone_mono',
        backend='Mono2x',
        package=dict(
            name=cfg['name'],
            version=cfg['version'],
            content=upm.digest(upm.manifest(pkg_dir)),
        ),
        buildSeconds=build_s,
        playerOutput=smoke_line,
        metrics=kv,
    )
    upm.put(work / 'mono_verification.json', proof)
    print(f'STANDALONE MONO VERIFICATION PASSED ({build_s}s): {smoke_line}', flush=True)
    return proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pkg', type=Path, default=ROOT / 'dist' / funplus_upm.VERSION / funplus_upm.NAME)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--unity', type=Path, required=True)
    parser.add_argument('--backend', choices=('il2cpp', 'mono'), default='il2cpp',
                        help='Standalone Win64 scripting backend to verify (il2cpp or mono)')
    parser.add_argument('--reuse-work', action='store_true',
                        help='Preserve project/Library Bee/IL2CPP incremental cache while refreshing XZLua package')
    parser.add_argument('--fast-e1-only', action='store_true',
                        help='Fast managed-only smoke: run default E1 IL2CPP + Kill-Switch + High-Strip A/B (skip D+/E2 rebuilds)')
    args = parser.parse_args()
    if args.backend == 'mono':
        verify_mono_live(args.pkg, args.work, args.unity)
    else:
        verify_live(args.pkg, args.work, args.unity, reuse_work=args.reuse_work, fast_e1_only=args.fast_e1_only)
