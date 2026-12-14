using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using UnityEngine;
using UnityEngine.Scripting;

namespace Bench
{
    [Preserve]
    [StructLayout(LayoutKind.Sequential)]
    public struct Vec3
    {
        public float x;
        public float y;
        public float z;

        [Preserve]
        public Vec3(float x, float y, float z)
        {
            this.x = x;
            this.y = y;
            this.z = z;
        }

        [Preserve]
        public static Vec3 operator +(Vec3 a, Vec3 b) => new Vec3(a.x + b.x, a.y + b.y, a.z + b.z);
    }

    [Preserve]
    public class Unit
    {
        public int Hp = 10000;
        public int MaxHp = 10000;
        public int Atk = 180;
        public int Def = 45;
        public int CritPct { get; set; } = 25;

        [Preserve]
        public Unit() { }

        [Preserve]
        public int ApplyDamage(int dmg)
        {
            Hp -= dmg;
            if (Hp < 100) Hp = MaxHp;
            return Hp;
        }
    }

    [Preserve]
    public interface IBenchLuaProxy
    {
        int Compute(int a, int b);
        int Score { get; set; }
    }

    [Preserve]
    public class BenchTarget
    {
        public static int StaticInt = 42;
        [Preserve] public static int StaticAdd(int a, int b) => a + b;

        public int IntField = 7;
        public int IntProp { get; set; } = 13;
        public string StrField = "hero_knight_001";
        public Vector3 UnityPos = new Vector3(1f, 2f, 3f);
        public Vec3 CustomPos = new Vec3(1f, 2f, 3f);
        public Transform Trans;
        public BenchTarget Other;
        public int[] Arr = new int[] { 10, 20, 30, 40, 50 };
        public List<int> List = new List<int> { 100, 200, 300 };
        public Dictionary<string, int> Dict = new Dictionary<string, int>
        {
            ["hp"] = 500,
            ["mp"] = 250,
            ["atk"] = 88,
            ["def"] = 35
        };
        public List<Vector3> EcsPos;
        public List<Vector3> EcsVel;
        public Unit Attacker;
        public Unit Defender;

        public event Action<int> OnHit;

        [Preserve]
        public BenchTarget()
        {
            Other = this;
            var go = new GameObject("BenchGO");
            Trans = go.transform;
            Trans.position = new Vector3(1f, 2f, 3f);

            EcsPos = new List<Vector3>(1000);
            EcsVel = new List<Vector3>(1000);
            for (int i = 0; i < 1000; i++)
            {
                EcsPos.Add(new Vector3(i * 0.1f, i * 0.2f, i * 0.3f));
                EcsVel.Add(new Vector3(0.01f, 0.02f, 0.03f));
            }

            Attacker = new Unit { Hp = 10000, MaxHp = 10000, Atk = 220, Def = 50, CritPct = 25 };
            Defender = new Unit { Hp = 10000, MaxHp = 10000, Atk = 150, Def = 60, CritPct = 10 };
        }

        [Preserve] public int Add(int a, int b) => a + b;
        [Preserve] public int TakeObj(BenchTarget o) => o.IntField;
        [Preserve] public int StrLen(string s) => s.Length;
        [Preserve] public Vector3 MoveUnityVec3(Vector3 v) => new Vector3(v.x + 1f, v.y + 2f, v.z + 3f);
        [Preserve] public Vec3 MoveCustomVec3(Vec3 v) => new Vec3(v.x + 1f, v.y + 2f, v.z + 3f);
        [Preserve] public int Overload(int a) => a + 1;
        [Preserve] public int Overload(string s) => s.Length;
        [Preserve] public int ComputeOut(int a, out int doubled) { doubled = a * 2; return a + 1; }
        [Preserve] public void FireHit(int dmg) => OnHit?.Invoke(dmg);

        [Preserve]
        public static void EnsureAotInstantiations()
        {
            var t = new BenchTarget();
            _ = t.List[0];
            t.List[0] = 100;
            _ = t.Dict["hp"];
            t.Dict["hp"] = 500;
            _ = t.Arr[0];
            t.Arr[0] = 10;
            _ = t.EcsPos[0];
            t.EcsPos[0] = t.EcsPos[0] + t.EcsVel[0];
            t.Trans.position = new Vector3(1f, 2f, 3f);
            _ = t.Trans.position;
            Action<int> cb = x => { };
            t.OnHit += cb;
            t.OnHit -= cb;
            t.FireHit(1);
            _ = t.MoveUnityVec3(new Vector3(1f, 2f, 3f) + new Vector3(4f, 5f, 6f));
            _ = t.MoveCustomVec3(new Vec3(1f, 2f, 3f) + new Vec3(4f, 5f, 6f));
            int outVal;
            _ = t.ComputeOut(5, out outVal);
            _ = t.Overload(1) + t.Overload("a") + t.Add(1, 2) + t.TakeObj(t) + t.StrLen("abc") + StaticAdd(1, 2);
            _ = t.Defender.ApplyDamage(10);
            _ = t.Attacker.CritPct;
            t.Attacker.CritPct = 25;
            UnityEngine.Object.DestroyImmediate(t.Trans.gameObject);
        }
    }

    public struct BenchResult
    {
        public string Name;
        public double MedianNs;
        public double BytesPerOp;
    }

    public static class BenchSuite
    {
        public static string BuildLuaScript(bool isUpstreamZLua)
        {
            string typeHeader = isUpstreamZLua
                ? @"
local Target = CSharp['Assembly-CSharp'].Bench.BenchTarget
local CustomVec3 = CSharp['Assembly-CSharp'].Bench.Vec3
local Vector3 = CSharp['UnityEngine.CoreModule'].UnityEngine.Vector3
"
                : @"
local Target = CS.Bench.BenchTarget
local CustomVec3 = CS.Bench.Vec3
local Vector3 = CS.UnityEngine.Vector3
";

            string nsExpr = isUpstreamZLua
                ? "CSharp['Assembly-CSharp'].Bench.BenchTarget.StaticInt"
                : "CS.Bench.BenchTarget.StaticInt";

            string uVecAdd = isUpstreamZLua
                ? "Vector3.op_Addition(uv1, uv2)"
                : "uv1 + uv2";

            string cVecAdd = isUpstreamZLua
                ? "CustomVec3.op_Addition(cv1, cv2)"
                : "cv1 + cv2";

            string listGet = isUpstreamZLua
                ? "list:get_Item(0)"
                : "list[0]";

            string evAdd = isUpstreamZLua
                ? "obj:add_OnHit(cb)"
                : "obj:OnHit('+', cb)";

            string evRem = isUpstreamZLua
                ? "obj:remove_OnHit(cb)"
                : "obj:OnHit('-', cb)";

            string evFireAdd = isUpstreamZLua
                ? "obj:add_OnHit(fire_cb)"
                : "obj:OnHit('+', fire_cb)";

            string evFireRem = isUpstreamZLua
                ? "obj:remove_OnHit(fire_cb)"
                : "obj:OnHit('-', fire_cb)";

            string ecsStep = isUpstreamZLua
                ? "ecsPos:set_Item(i, Vector3.op_Addition(ecsPos:get_Item(i), ecsVel:get_Item(i)))"
                : "ecsPos[i] = ecsPos[i] + ecsVel[i]";

            string ecsReadLast = isUpstreamZLua
                ? "ecsPos:get_Item(999).x"
                : "ecsPos[999].x";

            string moduleExport = isUpstreamZLua
                ? @"
return {
    bench_check = bench_check,
    bench_inst_field_get = bench_inst_field_get,
    bench_inst_field_set = bench_inst_field_set,
    bench_inst_prop_get = bench_inst_prop_get,
    bench_inst_prop_set = bench_inst_prop_set,
    bench_inst_str_field_get = bench_inst_str_field_get,
    bench_static_field_get = bench_static_field_get,
    bench_cs_namespace_cached = bench_cs_namespace_cached,
    bench_uvec3_field_get = bench_uvec3_field_get,
    bench_uvec3_construct = bench_uvec3_construct,
    bench_uvec3_add_op = bench_uvec3_add_op,
    bench_uvec3_method = bench_uvec3_method,
    bench_transform_pos_get_set = bench_transform_pos_get_set,
    bench_cvec3_field_get = bench_cvec3_field_get,
    bench_cvec3_construct = bench_cvec3_construct,
    bench_cvec3_add_op = bench_cvec3_add_op,
    bench_cvec3_method = bench_cvec3_method,
    bench_inst_method_int = bench_inst_method_int,
    bench_inst_method_obj = bench_inst_method_obj,
    bench_inst_method_str = bench_inst_method_str,
    bench_static_method_int = bench_static_method_int,
    bench_overload_method_int = bench_overload_method_int,
    bench_out_param_method = bench_out_param_method,
    bench_array_get_set = bench_array_get_set,
    bench_list_indexer_get = bench_list_indexer_get,
    bench_dict_indexer_get = bench_dict_indexer_get,
    bench_event_add_remove = bench_event_add_remove,
    bench_event_fire = bench_event_fire,
    lua_add_two = lua_add_two,
    lua_uvec3_pass = lua_uvec3_pass,
    lua_cvec3_pass = lua_cvec3_pass,
    lua_str_len = lua_str_len,
    bench_pure_int_loop = bench_pure_int_loop,
    bench_pure_float_loop = bench_pure_float_loop,
    bench_pure_fib24 = bench_pure_fib24,
    bench_game_ecs_1000 = bench_game_ecs_1000,
    bench_game_combat_pipeline = bench_game_combat_pipeline,
}
"
                : "";

            return typeHeader + @"
local obj = Target()
local other = Target()
local uv1 = Vector3(1, 2, 3)
local uv2 = Vector3(4, 5, 6)
local cv1 = CustomVec3(1, 2, 3)
local cv2 = CustomVec3(4, 5, 6)
local trans = obj.Trans
local arr = obj.Arr
local list = obj.List
local dict = obj.Dict
local ecsPos = obj.EcsPos
local ecsVel = obj.EcsVel
local attacker = obj.Attacker
local defender = obj.Defender
local sampleStr = 'hero_knight_001'

-- Category 1: Basic Members & Namespace
function bench_inst_field_get(n)
    local s = 0
    for i = 1, n do
        s = s + obj.IntField
    end
    return s
end

function bench_inst_field_set(n)
    for i = 1, n do
        obj.IntField = i
    end
    obj.IntField = 7
end

function bench_inst_prop_get(n)
    local s = 0
    for i = 1, n do
        s = s + obj.IntProp
    end
    return s
end

function bench_inst_prop_set(n)
    for i = 1, n do
        obj.IntProp = i
    end
    obj.IntProp = 13
end

function bench_inst_str_field_get(n)
    local s = 0
    for i = 1, n do
        s = s + #obj.StrField
    end
    return s
end

function bench_static_field_get(n)
    local s = 0
    for i = 1, n do
        s = s + Target.StaticInt
    end
    return s
end

function bench_cs_namespace_cached(n)
    local s = 0
    for i = 1, n do
        s = s + " + nsExpr + @"
    end
    return s
end

-- Category 2: UnityEngine.Vector3, Transform & Custom Struct
function bench_uvec3_field_get(n)
    local s = 0
    for i = 1, n do
        local v = obj.UnityPos
        s = s + v.x
    end
    return s
end

function bench_uvec3_construct(n)
    local s = 0
    for i = 1, n do
        local v = Vector3(1, 2, 3)
        s = s + v.x
    end
    return s
end

function bench_uvec3_add_op(n)
    local v = uv1
    for i = 1, n do
        v = " + uVecAdd + @"
    end
    return v.x
end

function bench_uvec3_method(n)
    local v = uv1
    for i = 1, n do
        v = obj:MoveUnityVec3(uv1)
    end
    return v.x
end

function bench_transform_pos_get_set(n)
    local s = 0
    for i = 1, n do
        trans.position = uv1
        local p = trans.position
        s = s + p.x
    end
    return s
end

function bench_cvec3_field_get(n)
    local s = 0
    for i = 1, n do
        local v = obj.CustomPos
        s = s + v.x
    end
    return s
end

function bench_cvec3_construct(n)
    local s = 0
    for i = 1, n do
        local v = CustomVec3(1, 2, 3)
        s = s + v.x
    end
    return s
end

function bench_cvec3_add_op(n)
    local v = cv1
    for i = 1, n do
        v = " + cVecAdd + @"
    end
    return v.x
end

function bench_cvec3_method(n)
    local v = cv1
    for i = 1, n do
        v = obj:MoveCustomVec3(cv1)
    end
    return v.x
end

-- Category 3: Methods, Containers & Events
function bench_inst_method_int(n)
    local s = 0
    for i = 1, n do
        s = s + obj:Add(i, 3)
    end
    return s
end

function bench_inst_method_obj(n)
    local s = 0
    for i = 1, n do
        s = s + obj:TakeObj(other)
    end
    return s
end

function bench_inst_method_str(n)
    local s = 0
    for i = 1, n do
        s = s + obj:StrLen(sampleStr)
    end
    return s
end

function bench_static_method_int(n)
    local s = 0
    for i = 1, n do
        s = s + Target.StaticAdd(i, 3)
    end
    return s
end

function bench_overload_method_int(n)
    local s = 0
    for i = 1, n do
        s = s + obj:Overload(i)
    end
    return s
end

function bench_out_param_method(n)
    local s = 0
    for i = 1, n do
        local r, d = obj:ComputeOut(i)
        s = s + r + d
    end
    return s
end

function bench_array_get_set(n)
    local s = 0
    for i = 1, n do
        arr[0] = i
        s = s + arr[0]
    end
    return s
end

function bench_list_indexer_get(n)
    local s = 0
    for i = 1, n do
        s = s + " + listGet + @"
    end
    return s
end

function bench_dict_indexer_get(n)
    local s = 0
    for i = 1, n do
        s = s + dict:get_Item('hp')
    end
    return s
end

function bench_event_add_remove(n)
    local function cb(x) end
    for i = 1, n do
        " + evAdd + @"
        " + evRem + @"
    end
end

local fire_acc = 0
local function fire_cb(dmg)
    fire_acc = fire_acc + dmg
end

function bench_event_fire(n)
    fire_acc = 0
    " + evFireAdd + @"
    for i = 1, n do
        obj:FireHit(1)
    end
    " + evFireRem + @"
    return fire_acc
end

-- Category 4: C#->Lua Targets
function lua_add_two(a, b)
    return a + b
end

function lua_uvec3_pass(v)
    return v
end

function lua_cvec3_pass(v)
    return v
end

function lua_str_len(s)
    return #s
end

bench_table = { score = 100 }

bench_proxy = {
    Score = 100,
    Compute = function(self, a, b)
        return a * 2 + b
    end
}

-- Category 5: Pure Lua Compute & Real-World Game Workloads
function bench_pure_int_loop(n)
    local s = 0
    for i = 1, n do
        s = s + (i * 3) - (i // 2)
    end
    return s
end

function bench_pure_float_loop(n)
    local acc = 1.0
    for i = 1, n do
        acc = acc * 0.999999 + 1.000001
    end
    return acc
end

local function fib(k)
    if k < 2 then return k end
    return fib(k - 1) + fib(k - 2)
end

function bench_pure_fib24(n)
    local s = 0
    for i = 1, n do
        s = s + fib(24)
    end
    return s
end

function bench_game_ecs_1000(frames)
    local lastX = 0
    for f = 1, frames do
        for i = 0, 999 do
            " + ecsStep + @"
        end
        lastX = " + ecsReadLast + @"
    end
    return lastX
end

function bench_game_combat_pipeline(n)
    local total = 0
    for i = 1, n do
        local atk = attacker.Atk
        local def = defender.Def
        local crit = attacker.CritPct
        local dmg = atk - def
        if (i % 4) == 0 then
            dmg = dmg + (dmg * crit) // 100
        end
        if dmg < 1 then dmg = 1 end
        total = total + defender:ApplyDamage(dmg)
    end
    return total
end

function bench_check()
    local r1 = bench_inst_field_get(200)
    local r2 = bench_uvec3_add_op(200)
    local r3 = bench_cvec3_add_op(200)
    local r4 = bench_out_param_method(10)
    local r5 = bench_event_fire(50)
    local r6 = bench_pure_fib24(1)
    local r7 = bench_transform_pos_get_set(10)
    local r8 = bench_game_combat_pipeline(20)
    local r9 = bench_game_ecs_1000(1)
    local ok = (r1 == 1400) and (r2 == 5) and (r3 == 5) and (r4 == 175) and (r5 == 50) and (r6 == 46368) and (r7 == 10) and (r8 > 0) and (r9 > 0)
    return ok and 'OK' or string.format('FAIL:%s,%s,%s,%s,%s,%s,%s,%s,%s', r1, r2, r3, r4, r5, r6, r7, r8, r9)
end
" + moduleExport;
        }

        public static BenchResult Measure(string name, int iterations, Action<int> body, int rounds = 5, int warmupOverride = -1)
        {
            int warmup = warmupOverride > 0
                ? warmupOverride
                : Math.Min(2000, Math.Max(5, iterations / 10));
            body(warmup);

            var nsPerOp = new double[rounds];
            double tickToNs = 1_000_000_000.0 / Stopwatch.Frequency;

            for (int r = 0; r < rounds; r++)
            {
                GC.Collect();
                GC.WaitForPendingFinalizers();
                GC.Collect();

                long t0 = Stopwatch.GetTimestamp();
                body(iterations);
                long t1 = Stopwatch.GetTimestamp();

                nsPerOp[r] = (t1 - t0) * tickToNs / iterations;
            }

            int gcProbeIters = Math.Min(iterations, 5000);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            GC.Collect();
            long memBefore = GC.GetTotalMemory(false);
            body(gcProbeIters);
            long memAfter = GC.GetTotalMemory(false);
            double bytesPerOp = Math.Max(0, memAfter - memBefore) / (double)gcProbeIters;

            Array.Sort(nsPerOp);
            return new BenchResult
            {
                Name = name,
                MedianNs = nsPerOp[rounds / 2],
                BytesPerOp = bytesPerOp,
            };
        }
    }
}
