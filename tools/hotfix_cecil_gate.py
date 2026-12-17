"""Real-execution Mono.Cecil multi-asmdef Hotfix.cs injection & IL verification gate.

Compiles XZLua.Runtime.dll, Game.Logic.dll (separate asmdef), Assembly-CSharp.dll
(hosting XZLuaDelegateBridge), and HotfixRunner.dll (from the ACTUAL patched Editor/Hotfix.cs),
then EXECUTES Hotfix.HotfixInject under Unity's .NET 6 runtime and inspects the resulting
IL & AssemblyReferences with Mono.Cecil.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

import csc_matrix
from freeze import ROOT, check
import funplus_upm
from workdirs import TEST_ROOT

RUNTIMECONFIG_NET6 = json.dumps({
    'runtimeOptions': {
        'tfm': 'net6.0',
        'framework': {
            'name': 'Microsoft.NETCore.App',
            'version': '6.0.21',
        },
    }
}, indent=2) + '\n'

GAME_LOGIC_HOTFIX_CS = r'''
using System;
using XLua;

namespace Game.Logic
{
    [Hotfix(HotfixFlag.Stateless)]
    public class LogicService
    {
        public int Value { get; set; }
        public LogicService(int v) { Value = v; }
        public int Sum(int a, int b) => a + b + Value;
        public bool TryParse(int x, ref int acc, out int doubled)
        {
            acc += x;
            doubled = x * 2;
            return true;
        }
        public int SumAll(params int[] xs)
        {
            int s = 0;
            if (xs != null) foreach (var v in xs) s += v;
            return s;
        }
    }

    [Hotfix(HotfixFlag.IntKey)]
    public class LogicIntKey
    {
        public int Add(int a, int b) => a + b;
        public T Echo<T>(T value) => value;
    }

    [Hotfix(HotfixFlag.Stateless)]
    public class GenericBox<T>
    {
        public T Item;
        public T Get() => Item;
    }
}
'''

ASSEMBLY_CSHARP_HOTFIX_CS = r'''
using System;
using Game.Logic;
using XLua;

namespace XLua
{
    public sealed class XZLuaDelegateBridge : DelegateBridge
    {
        public XZLuaDelegateBridge(int reference, LuaEnv env) : base(reference, env) {}
        public void __Gen_Delegate_Imp0(object self) {}
        public void __Gen_Delegate_Imp1(object self, int p0) {}
        public int __Gen_Delegate_Imp2(object self) => 0;
        public int __Gen_Delegate_Imp3(object self, int p0, int p1) => p0 + p1;
        public bool __Gen_Delegate_Imp4(object self, int p0, ref int p1, out int p2) { p2 = 0; return true; }
        public int __Gen_Delegate_Imp5(object self, params int[] p0) => 0;
        public int __Gen_Delegate_Imp6(object self, object p0) => 0;
        public override Delegate GetDelegateByType(Type type) => null;
    }
}

namespace App
{
    [Hotfix(HotfixFlag.IntKey)]
    public class MainHero
    {
        public int Hp;
        public int Add(int a, int b) => a + b + Hp;
        public T Identity<T>(T v) => v;
        public int UseLogic(LogicService svc) => svc.Sum(1, 2);
    }
}
'''

HOTFIX_RUNNER_CS = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Mono.Cecil;
using Mono.Cecil.Cil;

public static class HotfixGateRunner
{
    static void Require(bool cond, string msg)
    {
        if (!cond) throw new Exception("HOTFIX GATE FAIL: " + msg);
    }

    public static int Main(string[] args)
    {
        string workDir = args[0];
        string searchDir = args[1];
        string xluaDll = Path.Combine(workDir, "XZLua.Runtime.dll");
        string logicDll = Path.Combine(workDir, "Game.Logic.dll");
        string mainDll = Path.Combine(workDir, "Assembly-CSharp.dll");
        string logicMap = Path.Combine(workDir, "logic_id_map.lua.txt");
        string mainMap = Path.Combine(workDir, "main_id_map.lua.txt");

        var searchDirs = new[] { workDir, searchDir };
        var emptyCfg = new Dictionary<string, int>();

        if (args.Length >= 3 && args[2] == "--fail-check")
        {
            // 0.2.19 P2-4: Injecting a corrupt/missing assembly MUST set non-zero ExitCode and write to stderr!
            XLua.Hotfix.HotfixInject(Path.Combine(workDir, "DoesNotExist.dll"), xluaDll, searchDirs, logicMap, emptyCfg);
            return Environment.ExitCode;
        }

        Console.WriteLine("[1/4] Running Hotfix.HotfixInject on separate asmdef Game.Logic.dll...");
        XLua.Hotfix.HotfixInject(logicDll, xluaDll, searchDirs, logicMap, emptyCfg);

        Console.WriteLine("[2/4] Running Hotfix.HotfixInject on Assembly-CSharp.dll...");
        XLua.Hotfix.HotfixInject(mainDll, xluaDll, searchDirs, mainMap, emptyCfg);

        Console.WriteLine("[3/4] Verifying zero Windows file locks & idempotent re-injection...");
        // Overwrite-in-place test: fails immediately on Windows if Cecil left any file handle open!
        byte[] logicBytes = File.ReadAllBytes(logicDll);
        File.WriteAllBytes(logicDll, logicBytes);
        byte[] mainBytes = File.ReadAllBytes(mainDll);
        File.WriteAllBytes(mainDll, mainBytes);

        // Idempotent re-run must detect __XLUA_GEN_FLAG and skip cleanly.
        XLua.Hotfix.HotfixInject(logicDll, xluaDll, searchDirs, logicMap, emptyCfg);
        XLua.Hotfix.HotfixInject(mainDll, xluaDll, searchDirs, mainMap, emptyCfg);

        Console.WriteLine("[4/4] Inspecting injected IL & AssemblyReferences with Mono.Cecil...");
        using (var logicAsm = AssemblyDefinition.ReadAssembly(logicDll, new ReaderParameters { InMemory = true }))
        {
            Require(logicAsm.MainModule.Types.Any(t => t.Name == "__XLUA_GEN_FLAG"),
                "Game.Logic.dll missing __XLUA_GEN_FLAG (injection did not complete!)");
            var refs = logicAsm.MainModule.AssemblyReferences.Select(r => r.Name).ToList();
            Console.WriteLine("  Game.Logic AssemblyReferences: " + string.Join(", ", refs));
            Require(!refs.Any(r => string.Equals(r, "Assembly-CSharp", StringComparison.OrdinalIgnoreCase)),
                "CIRCULAR ASSEMBLY REFERENCE: Game.Logic.dll references Assembly-CSharp!");

            var logicIntKey = logicAsm.MainModule.Types.First(t => t.FullName == "Game.Logic.LogicIntKey");
            var echoMethod = logicIntKey.Methods.First(m => m.Name == "Echo");
            bool echoHasInvokeSession = echoMethod.Body.Instructions.Any(
                i => i.Operand is MethodReference mr && mr.Name == "InvokeSessionStart");
            Require(echoHasInvokeSession, "LogicIntKey.Echo<T> missing InvokeSessionStart injection!");
            // 0.2.19 P1-4: Cross-assembly generic IntKey MUST downgrade to static delegate field (NEVER collide on global slot 0!)
            bool echoHasStaticField = logicIntKey.Fields.Any(f => f.Name.Contains("Hotfix") && f.Name.Contains("Echo"));
            Require(echoHasStaticField, "P1-4 REGRESSION: cross-asmdef LogicIntKey.Echo<T> did not downgrade to static delegate field!");

            var addMethod = logicIntKey.Methods.First(m => m.Name == "Add");
            bool addHasBridgeField = logicIntKey.Fields.Any(f => f.Name.Contains("Hotfix") && f.Name.Contains("Add"));
            Require(addHasBridgeField, "LogicIntKey.Add missing injected hotfix delegate field!");
        }

        string logicMapText = File.ReadAllText(logicMap);
        Console.WriteLine("  logic_id_map:\n" + logicMapText);
        Require(!logicMapText.Contains("Echo"),
            "P1-4 REGRESSION: cross-asmdef LogicIntKey.Echo<T> emitted IntKey slot 0 colliding with Assembly-CSharp!");

        using (var mainAsm = AssemblyDefinition.ReadAssembly(mainDll, new ReaderParameters { InMemory = true }))
        {
            Require(mainAsm.MainModule.Types.Any(t => t.Name == "__XLUA_GEN_FLAG"),
                "Assembly-CSharp.dll missing __XLUA_GEN_FLAG!");
            var hero = mainAsm.MainModule.Types.First(t => t.FullName == "App.MainHero");
            var addM = hero.Methods.First(m => m.Name == "Add");
            bool callsDirectBridge = addM.Body.Instructions.Any(
                i => i.Operand is MethodReference mr && mr.DeclaringType.Name == "XZLuaDelegateBridge");
            Require(callsDirectBridge, "Same-assembly MainHero.Add did not emit direct XZLuaDelegateBridge call!");
        }

        string mainMapText = File.ReadAllText(mainMap);
        Console.WriteLine("  main_id_map:\n" + mainMapText);
        Require(mainMapText.Contains("App.MainHero") && mainMapText.Contains("Add") && mainMapText.Contains("Identity"),
            "Same-assembly IntKey methods missing from main_id_map!");

        Console.WriteLine("HOTFIX CECIL GATE PASSED 100%!");
        return 0;
    }
}
'''


def run_hotfix_gate(pkg_dir=None, work=None):
    ed = csc_matrix.find_unity_editor_data()
    if ed is None:
        return {'skipped': True, 'reason': 'Unity 2022.3 Editor Roslyn/dotnet not found'}
    cecil_dir = ed / 'il2cpp/build/deploy'
    cecil_dlls = sorted(cecil_dir.glob('Mono.Cecil*.dll'))
    check(bool(cecil_dlls), f'Mono.Cecil*.dll not found under {cecil_dir}')

    work_dir = Path(work) if work else (TEST_ROOT / 'hotfix-cecil-gate')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    if pkg_dir:
        pkg = Path(pkg_dir)
    else:
        pkg = funplus_upm.stage_managed_tree(work_dir / 'live-managed-pkg')

    bcl = csc_matrix._bcl_refs(ed, 'netstandard21')
    ue = csc_matrix._unity_refs(ed, include_editor=False)
    defines = ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER',
               'HOTFIX_ENABLE', 'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1']

    # 1. Compile XZLua.Runtime.dll, Game.Logic.dll, Assembly-CSharp.dll
    runtime_cs = sorted((pkg / 'Runtime').rglob('*.cs'))
    rc, out, rt_dll = csc_matrix._run_csc(ed, work_dir, 'XZLua.Runtime', runtime_cs, [*bcl, *ue], defines)
    check(rc == 0, f'XZLua.Runtime compile failed:\n{out}')

    logic_cs = work_dir / 'GameLogicHotfix.cs'
    logic_cs.write_text(GAME_LOGIC_HOTFIX_CS, encoding='utf-8')
    rc, out, logic_dll = csc_matrix._run_csc(ed, work_dir, 'Game.Logic', [logic_cs], [*bcl, *ue, rt_dll], defines)
    check(rc == 0, f'Game.Logic compile failed:\n{out}')

    main_cs = work_dir / 'AssemblyCSharpHotfix.cs'
    main_cs.write_text(ASSEMBLY_CSHARP_HOTFIX_CS, encoding='utf-8')
    rc, out, _ = csc_matrix._run_csc(ed, work_dir, 'Assembly-CSharp', [main_cs], [*bcl, *ue, rt_dll, logic_dll], defines)
    check(rc == 0, f'Assembly-CSharp compile failed:\n{out}')

    # 2. Compile HotfixRunner.dll (actual Editor/Hotfix.cs + runner under HOTFIX_ENABLE;XLUA_GENERAL)
    runner_dir = work_dir / 'runner'
    runner_dir.mkdir()
    for dll in cecil_dlls:
        shutil.copy2(dll, runner_dir / dll.name)
    runner_cs = runner_dir / 'HotfixRunner.cs'
    runner_cs.write_text(HOTFIX_RUNNER_CS, encoding='utf-8')
    hotfix_cs = pkg / 'Editor/Hotfix.cs'

    # Compile runner targeting net6.0 runtime libraries from Unity's NetCoreRuntime
    net6_dir = ed / 'NetCoreRuntime/shared/Microsoft.NETCore.App/6.0.21'
    check(net6_dir.is_dir(), f'Unity NetCoreRuntime 6.0.21 missing: {net6_dir}')
    net6_refs = sorted(
        p for p in net6_dir.glob('*.dll')
        if p.name.startswith(('System.', 'Microsoft.', 'netstandard', 'mscorlib'))
        and '.Native.' not in p.name
        and p.name != 'System.Private.CoreLib.dll'
    )
    net6_refs.insert(0, net6_dir / 'System.Private.CoreLib.dll')
    rc, out, runner_dll = csc_matrix._run_csc(
        ed, runner_dir, 'HotfixRunner',
        [hotfix_cs, runner_cs],
        [*net6_refs, *cecil_dlls],
        ['HOTFIX_ENABLE', 'XLUA_GENERAL', 'XLUA_HOTFIX_NO_MAIN'],
        target='exe',
    )
    check(rc == 0, f'HotfixRunner compile failed:\n{out}')
    (runner_dir / 'HotfixRunner.runtimeconfig.json').write_text(RUNTIMECONFIG_NET6, encoding='utf-8')

    # Copy netstandard.dll into work_dir so Cecil's DefaultAssemblyResolver resolves netstandard cleanly
    shutil.copy2(ed / 'NetStandard/ref/2.1.0/netstandard.dll', work_dir / 'netstandard.dll')

    dotnet = ed / 'NetCoreRuntime/dotnet.exe'
    proc = subprocess.run(
        [str(dotnet), str(runner_dll), str(work_dir), str(ed / 'Managed/UnityEngine')],
        cwd=runner_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    print(proc.stdout, end='', flush=True)
    check(proc.returncode == 0, f'HotfixRunner execution failed (rc={proc.returncode}):\n{proc.stdout}')
    check('Error:' not in proc.stdout, f'HotfixRunner logged an Error:\n{proc.stdout}')

    # 0.2.19 P2-4: Verify HotfixInject exits with non-zero code AND writes Error: to stderr on failure!
    fail_proc = subprocess.run(
        [str(dotnet), str(runner_dll), str(work_dir), str(ed / 'Managed/UnityEngine'), '--fail-check'],
        cwd=runner_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    check(fail_proc.returncode != 0, f'P2-4 REGRESSION: HotfixInject swallowed failure with ExitCode=0! stderr={fail_proc.stderr!r}')
    check('Error:' in fail_proc.stderr, f'P2-4 REGRESSION: HotfixInject did not write Error: to stderr! stderr={fail_proc.stderr!r}')

    # 3. Real standalone XLuaHotfixInject CLI execution (#12): compile Editor/Hotfix.cs ALONE as exe
    #    and invoke it with Unity Editor's EXACT positional arguments:
    #      <injectAssemblyPath> <xluaAssemblyPath> <idMapFilePath> <hotfixCfgPath> [searchDirs...]
    cli_dir = work_dir / 'standalone-cli'
    cli_dir.mkdir()
    for dll in cecil_dlls:
        shutil.copy2(dll, cli_dir / dll.name)
    rc, out, cli_dll = csc_matrix._run_csc(
        ed, cli_dir, 'XLuaHotfixInject',
        [hotfix_cs],
        [*net6_refs, *cecil_dlls],
        ['HOTFIX_ENABLE', 'XLUA_GENERAL'],
        target='exe',
    )
    check(rc == 0, f'Standalone XLuaHotfixInject CLI compile failed:\n{out}')
    (cli_dir / 'XLuaHotfixInject.runtimeconfig.json').write_text(RUNTIMECONFIG_NET6, encoding='utf-8')

    # Re-compile a fresh un-injected Game.GenericOnly.dll containing ONLY a generic [Hotfix] class (#11 + #12)!
    gen_cs = cli_dir / 'GameGenericOnly.cs'
    gen_cs.write_text(
        'using XLua;\nnamespace GenTest {\n'
        '  [Hotfix]\n  public class Box<T> { public T Echo(T x) => x; }\n'
        '}\n',
        encoding='utf-8',
    )
    rc, out, gen_dll = csc_matrix._run_csc(ed, cli_dir, 'Game.GenericOnly', [gen_cs], [*bcl, *ue, rt_dll], defines)
    check(rc == 0, f'Game.GenericOnly compile failed:\n{out}')
    shutil.copy2(ed / 'NetStandard/ref/2.1.0/netstandard.dll', cli_dir / 'netstandard.dll')

    cfg_bin = cli_dir / 'hotfix_cfg_in_editor.data'
    cfg_bin.write_bytes(b'\x00\x00\x00\x00')  # BinaryWriter int32 count = 0
    id_map = cli_dir / 'out/hotfix_id_map.lua.txt'
    cli_proc = subprocess.run(
        [
            str(dotnet), str(cli_dll),
            str(gen_dll), str(rt_dll), str(id_map), str(cfg_bin),
            str(cli_dir), str(work_dir), str(ed / 'Managed/UnityEngine'),
        ],
        cwd=cli_dir,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
    )
    check(cli_proc.returncode == 0, f'Standalone XLuaHotfixInject CLI failed (rc={cli_proc.returncode}):\nstdout={cli_proc.stdout}\nstderr={cli_proc.stderr}')
    check('inject finish!' in cli_proc.stdout, f'Expected inject finish! in CLI stdout:\n{cli_proc.stdout}')
    check(id_map.is_file(), 'Standalone CLI did not generate hotfix_id_map.lua.txt')
    # Verify invalid arg count returns non-zero exit code
    bad_cli = subprocess.run(
        [str(dotnet), str(cli_dll)],
        cwd=cli_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
    )
    check(bad_cli.returncode != 0 and 'Usage:' in bad_cli.stderr, f'Expected non-zero usage error: rc={bad_cli.returncode} stderr={bad_cli.stderr!r}')

    return {'skipped': False, 'ok': True, 'output': proc.stdout + '\n' + cli_proc.stdout}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pkg', type=Path, default=None)
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    run_hotfix_gate(pkg_dir=args.pkg, work=args.work)


if __name__ == '__main__':
    main()
