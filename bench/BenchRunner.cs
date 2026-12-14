using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using Bench;
using UnityEngine;
using XLua;
using Debug = UnityEngine.Debug;

public static class BenchRunner
{
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Run()
    {
        string outPath = GetOutPath("results.txt");
        var sb = new StringBuilder();
        try
        {
            BenchTarget.EnsureAotInstantiations();
            string script = BenchSuite.BuildLuaScript(isUpstreamZLua: false);
            bool verifyWorkloads = Array.IndexOf(Environment.GetCommandLineArgs(), "-verifyWorkloads") >= 0;
            if (verifyWorkloads)
                script = script.Replace("function bench_check()", File.ReadAllText(outPath + ".lua"));


            var swStartup = Stopwatch.StartNew();
            var env = new LuaEnv();
            env.DoString(script);
            swStartup.Stop();

            var ver = env.DoString("return _VERSION")[0]?.ToString() ?? "?";
            sb.AppendLine($"ENGINE=Win64-IL2CPP LUA={ver}");
            sb.AppendLine(string.Format(CultureInfo.InvariantCulture, "METRIC|StartupMs|{0:F3}", swStartup.Elapsed.TotalMilliseconds));

            var checkFn = env.Global.Get<Func<string>>("bench_check");
            string checkRes = checkFn();
                if (verifyWorkloads)
                {
                    File.WriteAllText(outPath, checkRes, Encoding.UTF8);
                    Application.Quit(0);
                    return;
                }
            var proxyCheck = env.Global.Get<IBenchLuaProxy>("bench_proxy");
            bool proxyOk = (proxyCheck.Compute(10, 5) == 25) && (proxyCheck.Score == 100);
            sb.AppendLine($"CHECK|{checkRes}|proxyOk={proxyOk}");

            var results = new List<BenchResult>();

            void RunLua(string title, string luaFunc, int iters, int warmupOverride = -1)
            {
                var fn = env.Global.Get<Action<int>>(luaFunc);
                results.Add(BenchSuite.Measure(title, iters, n => fn(n), rounds: 5, warmupOverride: warmupOverride));
            }

            const int FAST = 200_000;
            const int MED = 100_000;
            const int HEAVY = 30_000;
            const int PURE_LOOP = 500_000;
            const int FIB_CALLS = 20;
            const int ECS_FRAMES = 200;

            // Category 1: Basic Members & Namespace
            RunLua("01. Lua->C# Instance Field Get (int)", "bench_inst_field_get", FAST);
            RunLua("02. Lua->C# Instance Field Set (int)", "bench_inst_field_set", FAST);
            RunLua("03. Lua->C# Instance Property Get (int)", "bench_inst_prop_get", FAST);
            RunLua("04. Lua->C# Instance Property Set (int)", "bench_inst_prop_set", FAST);
            RunLua("05. Lua->C# Instance String Field Get", "bench_inst_str_field_get", MED);
            RunLua("06. Lua->C# Static Field Get (int)", "bench_static_field_get", FAST);
            RunLua("07. Lua->C# Namespace Path Static Get", "bench_cs_namespace_cached", FAST);

            // Category 2: UnityEngine.Vector3, Transform & Custom Struct
            RunLua("08. Lua->C# UnityEngine.Vector3 Field Get", "bench_uvec3_field_get", MED);
            RunLua("09. Lua->C# UnityEngine.Vector3 Construct (1,2,3)", "bench_uvec3_construct", MED);
            RunLua("10. Lua->C# UnityEngine.Vector3 Operator +", "bench_uvec3_add_op", MED);
            RunLua("11. Lua->C# UnityEngine.Vector3 Method (v->v)", "bench_uvec3_method", MED);
            RunLua("12. Lua->C# UnityEngine.Transform.position Get+Set", "bench_transform_pos_get_set", HEAVY);
            RunLua("13. Lua->C# Custom Struct Field Get (Bench.Vec3)", "bench_cvec3_field_get", MED);
            RunLua("14. Lua->C# Custom Struct Construct Bench.Vec3(1,2,3)", "bench_cvec3_construct", MED);
            RunLua("15. Lua->C# Custom Struct Operator + (Bench.Vec3)", "bench_cvec3_add_op", MED);
            RunLua("16. Lua->C# Custom Struct Method (Bench.Vec3->Vec3)", "bench_cvec3_method", MED);

            // Category 3: Methods, Containers & Events
            RunLua("17. Lua->C# Instance Method (int,int->int)", "bench_inst_method_int", FAST);
            RunLua("18. Lua->C# Instance Method (class param)", "bench_inst_method_obj", FAST);
            RunLua("19. Lua->C# Instance Method (string->int)", "bench_inst_method_str", MED);
            RunLua("20. Lua->C# Static Method (int,int->int)", "bench_static_method_int", FAST);
            RunLua("21. Lua->C# Overloaded Method (int)", "bench_overload_method_int", FAST);
            RunLua("22. Lua->C# Method with out param (int->int,out)", "bench_out_param_method", MED);
            RunLua("23. Lua->C# Array Get+Set (int[] arr[0])", "bench_array_get_set", FAST);
            RunLua("24. Lua->C# List<int> Indexer Get", "bench_list_indexer_get", MED);
            RunLua("25. Lua->C# Dict<string,int> Indexer Get", "bench_dict_indexer_get", MED);
            RunLua("26. Lua->C# Event Add+Remove", "bench_event_add_remove", HEAVY);
            RunLua("27. Lua->C# Event Fire (C# invokes Lua)", "bench_event_fire", MED);

            // Category 4: C# -> Lua
            var addDel = env.Global.Get<Func<int, int, int>>("lua_add_two");
            results.Add(BenchSuite.Measure("28. C#->Lua Delegate Func<int,int,int>", FAST, n =>
            {
                int acc = 0;
                for (int i = 0; i < n; i++) acc += addDel(i, 3);
            }));

            var uVecDel = env.Global.Get<Func<Vector3, Vector3>>("lua_uvec3_pass");
            var sampleUV = new Vector3(1f, 2f, 3f);
            results.Add(BenchSuite.Measure("29. C#->Lua Delegate Func<Vector3,Vector3>", MED, n =>
            {
                Vector3 v = sampleUV;
                for (int i = 0; i < n; i++) v = uVecDel(sampleUV);
            }));

            var cVecDel = env.Global.Get<Func<Vec3, Vec3>>("lua_cvec3_pass");
            var sampleCV = new Vec3(1f, 2f, 3f);
            results.Add(BenchSuite.Measure("30. C#->Lua Delegate Func<Bench.Vec3,Vec3>", MED, n =>
            {
                Vec3 v = sampleCV;
                for (int i = 0; i < n; i++) v = cVecDel(sampleCV);
            }));

            var strDel = env.Global.Get<Func<string, int>>("lua_str_len");
            results.Add(BenchSuite.Measure("31. C#->Lua Delegate Func<string,int>", MED, n =>
            {
                int acc = 0;
                for (int i = 0; i < n; i++) acc += strDel("hero_knight_001");
            }));

            using (var tbl = env.Global.Get<LuaTable>("bench_table"))
            {
                results.Add(BenchSuite.Measure("32. C#->Lua LuaTable.Get<int>", MED, n =>
                {
                    int acc = 0;
                    for (int i = 0; i < n; i++) acc += tbl.Get<int>("score");
                }));

                results.Add(BenchSuite.Measure("33. C#->Lua LuaTable.Set<int>", MED, n =>
                {
                    for (int i = 0; i < n; i++) tbl.Set("score", i);
                }));
            }

            using (var luaFn = env.Global.Get<LuaFunction>("lua_add_two"))
            {
                results.Add(BenchSuite.Measure("34. C#->Lua LuaFunction.Func<int,int,int>", MED, n =>
                {
                    int acc = 0;
                    for (int i = 0; i < n; i++) acc += luaFn.Func<int, int, int>(i, 3);
                }));
            }

            var proxy = env.Global.Get<IBenchLuaProxy>("bench_proxy");
            results.Add(BenchSuite.Measure("35. C#->Lua [CSharpCallLua] Interface Proxy", MED, n =>
            {
                int acc = 0;
                for (int i = 0; i < n; i++) acc += proxy.Compute(i, 3);
            }));

            // Category 5: Pure Lua Compute & Real-World Game Workloads
            RunLua("36. Pure Lua Int Arithmetic Loop (per iter)", "bench_pure_int_loop", PURE_LOOP);
            RunLua("37. Pure Lua Float Math Loop (per iter)", "bench_pure_float_loop", PURE_LOOP);
            RunLua("38. Pure Lua Recursive Fib(24) (per call)", "bench_pure_fib24", FIB_CALLS, warmupOverride: 3);
            RunLua("39. Real Game: 1000-Entity Vector3 Update (per frame)", "bench_game_ecs_1000", ECS_FRAMES, warmupOverride: 10);
            RunLua("40. Real Game: RPG Combat Damage Pipeline (per hit)", "bench_game_combat_pipeline", MED);

            foreach (var r in results)
            {
                sb.AppendLine(string.Format(CultureInfo.InvariantCulture,
                    "ROW|{0}|{1:F4}|{2:F4}", r.Name, r.MedianNs, r.BytesPerOp));
            }
            sb.AppendLine("DONE_OK");
        }
        catch (Exception ex)
        {
            sb.AppendLine("ERROR|" + ex);
            Debug.LogException(ex);
        }

        File.WriteAllText(outPath, sb.ToString(), Encoding.UTF8);
        Debug.Log("[BenchRunner] Wrote results to: " + outPath);
        Application.Quit(0);
    }

    private static string GetOutPath(string defaultName)
    {
        var args = Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length - 1; i++)
        {
            if (args[i] == "-benchOut") return args[i + 1];
        }
        return Path.Combine(AppDomain.CurrentDomain.BaseDirectory, defaultName);
    }
}
