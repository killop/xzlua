"""Live Unity 2022.3 verification of com.funplus.xzlua unified package & UI engine switching (E1 -> D+ -> E2 -> E1)."""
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

SMOKE_RUNTIME = r'''using System;
using System.Runtime.InteropServices;
using UnityEngine;
using XLua;

namespace UnifiedSmoke
{
    public static class SmokeConfig
    {
        [LuaCallCSharp]
        public static readonly System.Collections.Generic.List<Type> LuaCall = new System.Collections.Generic.List<Type>
        {
            typeof(Vector3),
        };
    }

    [LuaCallCSharp]
    public sealed class Hero
    {
        public int Hp = 100;
        public Vector3 Pos = new Vector3(1f, 2f, 3f);
        public int Add(int a, int b) => a + b;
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

        public static void Run()
        {
            using (var env = new LuaEnv())
            {
                var hero = new Hero();
                env.Global.Set("hero", hero);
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
                    return s, hero.Hp, math.floor(v.x + v.y + v.z + 0.5)
                ");
                long sum = Convert.ToInt64(res[0]);
                int hp = Convert.ToInt32(res[1]);
                int vec = Convert.ToInt32(res[2]);
                if (sum != 500500 || hp != 123 || vec != 15)
                    throw new Exception($"Unexpected Lua result: sum={sum} hp={hp} vec={vec}");

                bool inlineVec = xzlua_inline_vectors() != 0;
                int jit = XZDiagnostics.xzlua_jit_enabled();
                ulong jitEntries = XZDiagnostics.xzlua_jit_entries();
                bool fast = env.NativeFastPathActive;
                uint abi = XZDiagnostics.NativeAbiMask;
                Debug.Log($"XZSMOKE|inline={inlineVec}|jit={jit}|jitEntries={jitEntries}|fast={fast}|abi={abi}|sum={sum}|hp={hp}|vec={vec}");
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
            }

            // Verify W^X guard rules
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.iOS)))
                throw new Exception("E2 on iOS must be blocked");
            if (string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E2", BuildTarget.PS5)))
                throw new Exception("E2 on PS5 must be blocked");
            if (!string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("E1", BuildTarget.iOS)))
                throw new Exception("E1 on iOS must be allowed");
            if (!string.IsNullOrEmpty(XZLuaEngineSwitcher.ValidateBuildTarget("D+", BuildTarget.PS5)))
                throw new Exception("D+ on PS5 must be allowed");

            // Verify SettingsProvider constructs cleanly
            var provider = XZLuaSettingsProvider.CreateProvider();
            if (provider == null || provider.label != "XZLua")
                throw new Exception("SettingsProvider failed");

            string detected = XZLuaEngineSwitcher.DetectInstalledEngine(manifest);
            var issues = XZLuaEngineSwitcher.VerifyEngineChecksums(detected);
            if (issues.Count > 0)
                throw new Exception("Checksum issues: " + string.Join("; ", issues));

            Debug.Log($"XZUI_OK|pkg={manifest.packageName}|ver={manifest.packageVersion}|detected={detected}|engines={ids}");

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


def verify_live(pkg_dir, work, unity):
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

    # Copy unified package to sibling XZLua/ (matching HANDOFF-upstream-upm local workflow)
    shutil.copytree(pkg_dir, project / 'XZLua')
    upm.put(project / 'ProjectSettings/ProjectVersion.txt', 'm_EditorVersion: 2022.3.62f2\n')
    upm.put(project / 'Packages/manifest.json', dict(dependencies={
        funplus_upm.NAME: 'file:../XZLua',
        'com.unity.modules.jsonserialize': '1.0.0',
    }))
    upm.put(project / 'Assets/SmokeRunner.cs', SMOKE_RUNTIME)
    upm.put(project / 'Assets/Editor/SmokeHarness.cs', SMOKE_EDITOR)

    # Step 1: Verify manifest, upstream commit IDs, W^X guard, SettingsProvider, and default E1
    print('[1/5] Checking unified manifest, UI provider & W^X guard (default E1)...', flush=True)
    ui_log = work / 'ui-check.log'
    run_unity(unity, project, 'UnifiedSmokeEditor.Harness.CheckManifestAndUi', ui_log, base_env)
    ui_line = next((l for l in ui_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZUI_OK|')), None)
    check(ui_line is not None, 'XZUI_OK marker missing in ' + str(ui_log))
    ui_info = parse_kv(ui_line, 'XZUI_OK')
    check(ui_info['detected'] == 'E1', 'expected default E1: ' + str(ui_info))
    print('  UI OK:', ui_info, flush=True)

    results = {}
    sequence = [
        ('E1', False, dict(inline='True', jit='0', need_jit_entries=False)),
        ('D+', True,  dict(inline='False', jit='0', need_jit_entries=False)),
        ('E2', True,  dict(inline='True', jit='1', need_jit_entries=True)),
    ]

    for idx, (eng, do_switch, expect) in enumerate(sequence, start=2):
        tag = dict(funplus_upm.ENGINES)[eng]
        if do_switch:
            print(f'[{idx}/5] Switching engine to {eng} via XZLuaEngineSwitcher...', flush=True)
            sw_log = work / f'switch-{tag}.log'
            run_unity(unity, project, 'CSObjectWrapEditor.XZLuaEngineSwitcher.SwitchEngineFromCommandLine',
                      sw_log, dict(base_env, XZ_ENGINE=eng))
            sw_line = next((l for l in sw_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZSWITCH|')), None)
            check(sw_line is not None and ('|Applied|' in sw_line or '|AlreadyActive|' in sw_line),
                  f'Switch to {eng} failed: {sw_line}')
            print('  Switch:', sw_line, flush=True)
            # Verify ProjectSettings/XZLuaSettings.json updated
            ps = json.loads((project / 'ProjectSettings/XZLuaSettings.json').read_text('utf8'))
            check(ps['engine'] == eng and not ps['pendingEditorRestart'], 'ProjectSettings mismatch: ' + str(ps))
            # Verify active plugins match manifest SHA-256 (including iOS removal on E2!)
            expected_dll_sha = cfg['xzlua']['engines'][eng]['plugins']['x86_64/xlua.dll']
            actual_dll_sha = sha((project / 'XZLua/Runtime/Plugins/x86_64/xlua.dll').read_bytes())
            check(actual_dll_sha == expected_dll_sha, f'active DLL hash mismatch after switch to {eng}')
            ios_active = project / 'XZLua/Runtime/Plugins/iOS/libxlua.a'
            if eng == 'E2':
                check(not ios_active.exists() and not Path(str(ios_active) + '.meta').exists(),
                      'E2 must remove iOS/libxlua.a and its .meta')
            else:
                check(ios_active.is_file() and Path(str(ios_active) + '.meta').is_file(),
                      f'{eng} must have active iOS/libxlua.a and .meta')

        print(f'[{idx}/5] Building & running IL2CPP Player for {eng}...', flush=True)
        out_bin = work / f'bin-{tag}'
        bld_log = work / f'build-{tag}.log'
        t0 = time.monotonic()
        run_unity(unity, project, 'UnifiedSmokeEditor.Harness.BuildPlayer',
                  bld_log, dict(base_env, XZ_OUT_BIN=str(out_bin)))
        build_s = round(time.monotonic() - t0, 2)
        bld_line = next((l for l in bld_log.read_text('utf8', errors='replace').splitlines() if l.startswith('XZBUILD_OK|')), None)
        check(bld_line is not None and f'|{eng}|' in bld_line, f'Build marker mismatch for {eng}: {bld_line}')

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
        check(kv['fast'] == 'True' and kv['abi'] == '511', f'{eng} fast/abi mismatch: {kv}')
        if expect['need_jit_entries']:
            check(int(kv['jitEntries']) > 0, f'{eng} expected jitEntries > 0: {kv}')
        built_dll_sha = sha((out_bin / 'Control_Data/Plugins/x86_64/xlua.dll').read_bytes())
        expected_dll_sha = cfg['xzlua']['engines'][eng]['plugins']['x86_64/xlua.dll']
        check(built_dll_sha == expected_dll_sha, f'Player packaged wrong xlua.dll for {eng}')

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
        )
        print(f'  Player {eng} PASSED ({build_s}s): {kv}', flush=True)

    # Step 5: Switch back to default E1 and confirm clean restore
    print('[5/5] Restoring engine back to default E1...', flush=True)
    sw_back = work / 'switch-back-aot.log'
    run_unity(unity, project, 'CSObjectWrapEditor.XZLuaEngineSwitcher.SwitchEngineFromCommandLine',
              sw_back, dict(base_env, XZ_ENGINE='E1'))
    restored_sha = sha((project / 'XZLua/Runtime/Plugins/x86_64/xlua.dll').read_bytes())
    check(restored_sha == cfg['xzlua']['engines']['E1']['plugins']['x86_64/xlua.dll'], 'restore to E1 hash mismatch')
    ios_restored = project / 'XZLua/Runtime/Plugins/iOS/libxlua.a'
    check(ios_restored.is_file() and sha(ios_restored.read_bytes()) == cfg['xzlua']['engines']['E1']['plugins']['iOS/libxlua.a'],
          'restore to E1 iOS/libxlua.a mismatch')
    check(Path(str(ios_restored) + '.meta').read_bytes() == (pkg_dir / 'Runtime/Plugins/iOS/libxlua.a.meta').read_bytes(),
          'restore to E1 iOS/libxlua.a.meta GUID drift')

    proof = dict(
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
        engines=results,
        restoredToDefault=True,
    )
    out_json = work / 'switch_verification.json'
    upm.put(out_json, proof)
    print('ALL 3 ENGINES (E1 -> D+ -> E2 -> E1) VERIFIED IN REAL UNITY IL2CPP!', flush=True)
    return proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pkg', type=Path, default=ROOT / 'dist/0.2.14/com.funplus.xzlua')
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--unity', type=Path, required=True)
    verify_live(parser.parse_args().pkg, parser.parse_args().work, parser.parse_args().unity)
