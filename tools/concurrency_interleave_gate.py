"""Tier-1 Industrial Gate: Systematic Concurrency Interleaving Torture (managed locks & teardown).

Stress-tests deterministic barrier/yield-injected thread interleavings across:
1. Concurrent LuaEnv.Dispose() x Tick() x DoString() x DetachEvents() (P2-6 idempotency & deadlock check)
2. Concurrent DelegateBridge.InvokeSessionStart/InParam/Invoke/InvokeSessionEnd under HOTFIX_ENABLE +
   re-entrant LuaEnv disposal inside an active session (verifying zero Monitor lock leak!)
3. Concurrent multi-LuaEnv creation, ObjectTranslatorPool lookup, and teardown under THREAD_SAFE.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

import csc_matrix
from freeze import ROOT, check
import funplus_upm
import managed_runtime_torture
from workdirs import TEST_ROOT

CONCURRENCY_APP_CS = r'''
using System;
using System.Threading;
using System.Threading.Tasks;
using XLua;
using LuaAPI = XLua.LuaDLL.Lua;

public static class ConcurrencyProgram
{
    static void Require(bool cond, string msg)
    {
        if (!cond) throw new Exception("CONCURRENCY GATE FAIL: " + msg);
    }

    public static int Main(string[] args)
    {
        GC.KeepAlive(typeof(System.MonoType));
        DelegateBridge.Gen_Flag = true;

        // Schedule 1: 32 rounds x 8 threads racing Dispose() + Tick() + DetachEvents() + DoString()
        for (int round = 0; round < 32; round++)
        {
            var env = new LuaEnv();
            env.DoString("acc = 0; function step(v) acc = acc + v; return acc end");
            var gate = new CountdownEvent(8);
            var tasks = new Task[8];
            for (int t = 0; t < 8; t++)
            {
                int tid = t;
                tasks[t] = Task.Run(() =>
                {
                    gate.Signal();
                    gate.Wait();
                    if ((tid + round) % 3 == 0) Thread.Yield();
                    try
                    {
                        if (tid < 3) env.Dispose();
                        else if (tid < 5) env.Tick();
                        else if (tid == 5) env.DetachEvents();
                        else env.DoString("step(1)");
                    }
                    catch (InvalidOperationException)
                    {
                        // Acceptable when racing DoString/Tick against Dispose; Dispose itself MUST NOT throw!
                        if (tid < 3) throw;
                    }
                });
            }
            Require(Task.WaitAll(tasks, TimeSpan.FromSeconds(15)), $"DEADLOCK in Dispose/Tick/DoString race round {round}!");
            env.Dispose(); // Must remain strictly idempotent after race!
        }

        // Schedule 2: Re-entrant LuaEnv.Dispose() inside HOTFIX_ENABLE InvokeSessionEnd (P2-6 lock-leak regression!)
        {
            var env = new LuaEnv();
            env.DoString("function noop(x) return x + 1 end");
            var flags = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Public;
            IntPtr rawL = (IntPtr)typeof(LuaEnv).GetField("rawL", flags).GetValue(env);
            object envLock = typeof(LuaEnv).GetProperty("luaEnvLock", flags).GetValue(env);
            int regIdx = LuaAPI.xlua_get_registry_index();
            LuaAPI.xlua_getglobal(rawL, "noop");
            int fnRef = LuaAPI.luaL_ref(rawL, regIdx);
            var bridge = new DelegateBridge(fnRef, env);
            bridge.InvokeSessionStart();
            bridge.InParam(41);
            bridge.Invoke(1);
            // Re-entrantly dispose env while holding Monitor lock, closing rawL = IntPtr.Zero!
            env.Dispose();
            // Now InvokeSessionEnd() hits luaEnv.L -> throws InvalidOperationException,
            // AND MUST STILL decrement _stackTop AND release luaEnvLock in finally!
            bool threwDisposed = false;
            try
            {
                bridge.InvokeSessionEnd();
            }
            catch (InvalidOperationException)
            {
                threwDisposed = true;
            }
            Require(threwDisposed, "Expected InvalidOperationException from InvokeSessionEnd on disposed LuaEnv");
            // Verify another thread can acquire luaEnvLock immediately (proving Monitor.Exit ran in finally!)
            var checkLock = Task.Run(() =>
            {
                bool entered = Monitor.TryEnter(envLock, TimeSpan.FromSeconds(3));
                if (entered) Monitor.Exit(envLock);
                return entered;
            });
            Require(checkLock.Wait(TimeSpan.FromSeconds(5)) && checkLock.Result,
                "P2-6 LOCK LEAK: luaEnvLock remained held after InvokeSessionEnd threw!");
        }

        // Schedule 3: 6 threads x 20 concurrent independent LuaEnv lifecycles (ObjectTranslatorPool contention)
        {
            var tasks = new Task[6];
            for (int t = 0; t < 6; t++)
            {
                int tid = t;
                tasks[t] = Task.Run(() =>
                {
                    for (int i = 0; i < 20; i++)
                    {
                        if ((i + tid) % 4 == 0) Thread.Yield();
                        using (var e = new LuaEnv())
                        {
                            var r = e.DoString($"return ({tid} + 1) * ({i} + 1)");
                            Require(Convert.ToInt32(r[0]) == (tid + 1) * (i + 1), "pool contention wrong result");
                        }
                    }
                });
            }
            Require(Task.WaitAll(tasks, TimeSpan.FromSeconds(30)), "DEADLOCK in ObjectTranslatorPool concurrent churn!");
        }

        Console.WriteLine("CONCURRENCY INTERLEAVING GATE PASSED 100% (32x8 races + InvokeSession lock check + 6x20 envs)!");
        return 0;
    }
}
'''


def run_concurrency_gate(pkg_dir=None, plugins_dir=None, work=None):
    if os.name != 'nt':
        return {'skipped': True, 'reason': 'Managed concurrency gate runs against Win64 xlua.dll on Windows'}
    ed = csc_matrix.find_unity_editor_data()
    if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
        return {'skipped': True, 'reason': 'Unity 2022.3 NetCoreRuntime not found'}

    pkg = Path(pkg_dir) if pkg_dir else (ROOT / 'dist' / funplus_upm.VERSION / 'com.funplus.xzlua')
    plug = Path(plugins_dir) if plugins_dir else (ROOT / 'test' / f'build-{funplus_upm.VERSION}' / 'win64')
    work_dir = Path(work) if work else (TEST_ROOT / 'concurrency-gate')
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
               'THREAD_SAFE', 'HOTFIX_ENABLE', 'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1']
    rc, out, rt_dll = csc_matrix._run_csc(ed, work_dir, 'XZLua.Runtime', runtime_cs, [*net6_refs, shim_dll], defines)
    check(rc == 0, f'XZLua.Runtime compile failed:\n{out}')

    app_cs = work_dir / 'ConcurrencyApp.cs'
    app_cs.write_text(CONCURRENCY_APP_CS, encoding='utf8')
    rc, out, app_dll = csc_matrix._run_csc(
        ed, work_dir, 'ConcurrencyApp', [app_cs], [*net6_refs, shim_dll, rt_dll], defines, target='exe',
    )
    check(rc == 0, f'ConcurrencyApp compile failed:\n{out}')
    (work_dir / 'ConcurrencyApp.runtimeconfig.json').write_text(managed_runtime_torture.RUNTIMECONFIG_NET6, encoding='utf8')

    aot_dll = plug / 'aot/xlua.dll'
    if not aot_dll.is_file():
        aot_dll = pkg / 'Plugins~/aot/x86_64/xlua.dll'
    shutil.copy2(aot_dll, work_dir / 'xlua.dll')

    dotnet = ed / 'NetCoreRuntime/dotnet.exe'
    proc = subprocess.run(
        [str(dotnet), str(app_dll)],
        cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf8', errors='replace',
    )
    print(proc.stdout, end='', flush=True)
    check(proc.returncode == 0, f'Concurrency gate failed (rc={proc.returncode}):\n{proc.stdout}')
    return {'skipped': False, 'ok': True, 'output': proc.stdout}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    run_concurrency_gate(work=args.work)


if __name__ == '__main__':
    main()
