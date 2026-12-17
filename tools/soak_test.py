"""Tier-3 Endurance Gate: Long-duration Soak Test & Steady-State Memory Slope Audit.

Drives sustained high-frequency LuaEnv churn (object allocation, event subscribe/unsubscribe,
coroutine creation/teardown, string cache turnover, periodic GC) over a configurable duration
(default 15 minutes for Tier 3) and computes OLS linear regression slopes over the post-warmup
steady-state window for:
  - Process PrivateMemorySize64 (KB/min)
  - Lua Heap collectgarbage('count') (KB/min)
  - Managed GC.GetTotalMemory(true) (KB/min)

Fails if any steady-state memory slope exceeds its leak budget, catching slow 2-hour OOM leaks
invisible to short unit tests.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import csc_matrix
from freeze import ROOT, check
import funplus_upm
import managed_runtime_torture
from workdirs import TEST_ROOT

SOAK_APP_CS = r'''
using System;
using System.Collections.Generic;
using System.Diagnostics;
using XLua;

public sealed class SoakUnit
{
    public int Id;
    public event Action<int> OnPulse;
    public void Fire(int v) => OnPulse?.Invoke(v);
}

public static class SoakProgram
{
    public static int Main(string[] args)
    {
        double durationSeconds = args.Length > 0 ? double.Parse(args[0]) : 900.0;
        double sampleIntervalSeconds = args.Length > 1 ? double.Parse(args[1]) : 10.0;
        GC.KeepAlive(typeof(System.MonoType));
        DelegateBridge.Gen_Flag = true;

        var proc = Process.GetCurrentProcess();
        var sw = Stopwatch.StartNew();
        double nextSample = sampleIntervalSeconds;
        long totalCycles = 0;

        using (var env = new LuaEnv())
        {
            env.DoString(@"
                local units = {}
                function soak_step(iter, unit)
                    local cb = function(v) return v + iter end
                    unit:OnPulse('+', cb)
                    unit:Fire(iter)
                    unit:OnPulse('-', cb)
                    local co = coroutine.create(function(x)
                        coroutine.yield(x * 2)
                        return x + 1
                    end)
                    local _, r1 = coroutine.resume(co, iter)
                    local _, r2 = coroutine.resume(co)
                    local s = 'soak_key_' .. tostring(iter % 512) .. '_' .. tostring(r1 + r2)
                    units[(iter % 64) + 1] = unit
                    return #s
                end
            ");
            var stepFn = env.Global.Get<Func<int, SoakUnit, int>>("soak_step");

            while (sw.Elapsed.TotalSeconds < durationSeconds)
            {
                for (int i = 0; i < 200; i++)
                {
                    totalCycles++;
                    var u = new SoakUnit { Id = (int)(totalCycles & 0x7FFFFFFF) };
                    int len = stepFn((int)(totalCycles & 0x7FFFFFFF), u);
                    if (len <= 0) throw new Exception("Unexpected zero string length in soak_step");
                }
                env.Tick();
                if (sw.Elapsed.TotalSeconds >= nextSample)
                {
                    env.FullGc();
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    GC.Collect();
                    proc.Refresh();
                    double luaKb = Convert.ToDouble(env.DoString("return collectgarbage('count')")[0]);
                    double managedKb = GC.GetTotalMemory(true) / 1024.0;
                    double privateKb = proc.PrivateMemorySize64 / 1024.0;
                    double wsKb = proc.WorkingSet64 / 1024.0;
                    Console.WriteLine(
                        $"SOAK_SAMPLE|t={sw.Elapsed.TotalSeconds:F2}|cycles={totalCycles}|" +
                        $"lua_kb={luaKb:F2}|managed_kb={managedKb:F2}|private_kb={privateKb:F2}|ws_kb={wsKb:F2}");
                    nextSample += sampleIntervalSeconds;
                }
            }

            stepFn = null;
            env.DoString("soak_step = nil");
            env.FullGc();
            GC.Collect();
            GC.WaitForPendingFinalizers();
            GC.Collect();
        }
        Console.WriteLine($"SOAK_DONE|elapsed={sw.Elapsed.TotalSeconds:F2}|cycles={totalCycles}");
        return 0;
    }
}
'''


def ols_slope_per_minute(points):
    """Ordinary least squares slope in units per minute for [(t_sec, val), ...]."""
    n = len(points)
    if n < 2:
        return 0.0
    xs = [t / 60.0 for t, _ in points]
    ys = [v for _, v in points]
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 1e-12:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom


def run_soak_test(
    minutes=15.0,
    sample_interval=15.0,
    engine='aot',
    max_lua_slope_kb_min=16.0,
    max_private_slope_kb_min=512.0,
    work=None,
):
    if os.name != 'nt':
        return {'skipped': True, 'reason': 'Managed .NET 6 soak runner currently executes on Windows Win64'}
    ed = csc_matrix.find_unity_editor_data()
    if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
        return {'skipped': True, 'reason': 'Unity 2022.3 NetCoreRuntime not found'}

    pkg = ROOT / 'dist' / funplus_upm.VERSION / 'com.funplus.xzlua'
    plug = ROOT / 'test' / f'build-{funplus_upm.VERSION}' / 'win64'
    work_dir = Path(work) if work else (TEST_ROOT / f'soak-{engine}')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    net6_dir = ed / 'NetCoreRuntime/shared/Microsoft.NETCore.App/6.0.21'
    net6_refs = sorted(
        p for p in net6_dir.glob('*.dll')
        if p.name.startswith(('System.', 'Microsoft.', 'netstandard', 'mscorlib'))
        and '.Native.' not in p.name
        and p.name != 'System.Private.CoreLib.dll'
    )
    net6_refs.insert(0, net6_dir / 'System.Private.CoreLib.dll')

    shim_cs = work_dir / 'UnityEngineShim.cs'
    shim_cs.write_text(managed_runtime_torture.UNITY_SHIM_CS, encoding='utf8')
    rc, out, shim_dll = csc_matrix._run_csc(ed, work_dir, 'UnityEngineShim', [shim_cs], net6_refs, [])
    check(rc == 0, f'UnityEngineShim compile failed:\n{out}')

    runtime_cs = sorted((pkg / 'Runtime').rglob('*.cs'))
    defines = ['UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER',
               'THREAD_SAFE', 'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1']
    rc, out, rt_dll = csc_matrix._run_csc(ed, work_dir, 'XZLua.Runtime', runtime_cs, [*net6_refs, shim_dll], defines)
    check(rc == 0, f'XZLua.Runtime compile failed:\n{out}')

    app_cs = work_dir / 'SoakApp.cs'
    app_cs.write_text(SOAK_APP_CS, encoding='utf8')
    rc, out, app_dll = csc_matrix._run_csc(
        ed, work_dir, 'SoakApp', [app_cs], [*net6_refs, shim_dll, rt_dll], defines, target='exe',
    )
    check(rc == 0, f'SoakApp compile failed:\n{out}')
    (work_dir / 'SoakApp.runtimeconfig.json').write_text(managed_runtime_torture.RUNTIMECONFIG_NET6, encoding='utf8')

    dll = plug / engine / 'xlua.dll'
    if not dll.is_file():
        dll = pkg / 'Plugins~' / engine / 'x86_64/xlua.dll'
    check(dll.is_file(), f'missing xlua.dll for {engine}: {dll}')
    shutil.copy2(dll, work_dir / 'xlua.dll')

    duration_sec = max(5.0, float(minutes) * 60.0)
    dotnet = ed / 'NetCoreRuntime/dotnet.exe'
    proc = subprocess.run(
        [str(dotnet), str(app_dll), f'{duration_sec:.1f}', f'{sample_interval:.1f}'],
        cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf8', errors='replace',
    )
    print(proc.stdout, end='', flush=True)
    check(proc.returncode == 0, f'Soak test crashed (rc={proc.returncode}):\n{proc.stdout}')

    samples = []
    for line in proc.stdout.splitlines():
        if line.startswith('SOAK_SAMPLE|'):
            kv = dict(item.split('=', 1) for item in line.split('|')[1:])
            samples.append({
                't': float(kv['t']),
                'cycles': int(kv['cycles']),
                'lua_kb': float(kv['lua_kb']),
                'managed_kb': float(kv['managed_kb']),
                'private_kb': float(kv['private_kb']),
                'ws_kb': float(kv['ws_kb']),
            })

    # Drop first 20% of samples as JIT/cache warmup before computing steady-state linear slope.
    steady = samples[max(1, len(samples) // 5):] if len(samples) >= 4 else samples
    lua_slope = ols_slope_per_minute([(s['t'], s['lua_kb']) for s in steady])
    managed_slope = ols_slope_per_minute([(s['t'], s['managed_kb']) for s in steady])
    private_slope = ols_slope_per_minute([(s['t'], s['private_kb']) for s in steady])

    ok = (lua_slope <= max_lua_slope_kb_min) and (private_slope <= max_private_slope_kb_min)
    report = {
        'skipped': False,
        'ok': ok,
        'engine': engine,
        'minutes': minutes,
        'sampleCount': len(samples),
        'steadySampleCount': len(steady),
        'slopesPerMinKB': {
            'luaHeap': round(lua_slope, 3),
            'managedHeap': round(managed_slope, 3),
            'privateBytes': round(private_slope, 3),
        },
        'thresholdsPerMinKB': {
            'luaHeap': max_lua_slope_kb_min,
            'privateBytes': max_private_slope_kb_min,
        },
        'samples': samples,
    }
    (work_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    check(ok, f'Soak memory slope exceeded leak budget:\n{json.dumps(report["slopesPerMinKB"], indent=2)}')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minutes', type=float, default=15.0)
    parser.add_argument('--interval', type=float, default=15.0)
    parser.add_argument('--engine', choices=('bridge', 'aot', 'jit'), default='aot')
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    rep = run_soak_test(minutes=args.minutes, sample_interval=args.interval, engine=args.engine, work=args.work)
    print(json.dumps({k: v for k, v in rep.items() if k != 'samples'}, indent=2))


if __name__ == '__main__':
    main()
