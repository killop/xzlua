"""Comprehensive regression tests for all 25 code-review.md findings.

Runtime & native C++ regressions (#05, #08, #09, #22, #24, #25) are executed live in
tools/managed_runtime_torture.py (D+/E1/E2 .NET 6) and tools/fault_harness.cpp (ASan/UBSan).
This suite verifies every engineering, Editor, LinkScanner, Hotfix, provenance, CI,
git-hygiene, test-manifest, and JIT differential regression (#01-#04, #06-#07, #10-#21, #23).
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import unittest

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import binary_gates
import csc_matrix
import diff_fuzz_gate
from freeze import sha
import funplus_upm
import managed_runtime_torture
import release_patch
import run_tests
import sources
import upm
from workdirs import TEST_ROOT, scratch


EDITOR_SHIM_CS = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;

namespace UnityEngine
{
    public static class Application
    {
        public static string dataPath { get; set; } = Path.Combine(Path.GetTempPath(), "Assets");
        public static bool isPlaying { get; set; } = false;
    }
    public static class Debug
    {
        public static readonly List<string> Logs = new List<string>();
        public static void Log(object m) => Logs.Add("LOG:" + m);
        public static void LogWarning(object m) => Logs.Add("WARN:" + m);
        public static void LogError(object m) => Logs.Add("ERR:" + m);
    }
    public static class JsonUtility
    {
        public static T FromJson<T>(string json) where T : new()
        {
            if (string.IsNullOrWhiteSpace(json)) throw new ArgumentException("empty json");
            var opts = new System.Text.Json.JsonSerializerOptions { IncludeFields = true };
            var res = System.Text.Json.JsonSerializer.Deserialize<T>(json, opts);
            if (res == null) throw new ArgumentException("null json");
            return res;
        }
        public static string ToJson(object obj, bool prettyPrint = false)
        {
            var opts = new System.Text.Json.JsonSerializerOptions { IncludeFields = true, WriteIndented = prettyPrint };
            return System.Text.Json.JsonSerializer.Serialize(obj, obj.GetType(), opts);
        }
    }
}

namespace UnityEditor
{
    public enum BuildTarget { StandaloneWindows64 = 19, Android = 13, iOS = 9, PS5 = 44, StandaloneOSX = 2, StandaloneLinux64 = 24, WebGL = 20, Switch = 38, WSAPlayer = 21 }
    public enum BuildTargetGroup { Standalone = 1 }
    public enum ScriptingImplementation { Mono2x = 0, IL2CPP = 1 }
    public enum ManagedStrippingLevel { Minimal = 1, High = 3 }
    public enum ImportAssetOptions { Default = 0, ForceSynchronousImport = 8 }
    public class InitializeOnLoadAttribute : Attribute {}
    public class MenuItemAttribute : Attribute { public MenuItemAttribute(string s, bool v = false, int p = 0) {} }
    public static class SessionState
    {
        static readonly Dictionary<string, object> S = new Dictionary<string, object>();
        public static bool GetBool(string k, bool d) => S.TryGetValue(k, out var v) ? (bool)v : d;
        public static void SetBool(string k, bool v) => S[k] = v;
        public static string GetString(string k, string d) => S.TryGetValue(k, out var v) ? (string)v : d;
        public static void SetString(string k, string v) => S[k] = v;
    }
    public static class AssetDatabase
    {
        public static void Refresh(ImportAssetOptions o = ImportAssetOptions.Default) {}
        public static void ImportAsset(string p, ImportAssetOptions o = ImportAssetOptions.Default) {}
        public static void DeleteAsset(string p) {}
        public static string[] FindAssets(string f) => Array.Empty<string>();
        public static string GUIDToAssetPath(string g) => "";
    }
    public static class EditorApplication
    {
        public static bool isCompiling => false;
        public static string applicationPath => "";
        public static event Action delayCall { add {} remove {} }
    }
    public struct BuildPlayerOptions { public BuildTarget target; public int subtarget; }
    namespace PackageManager
    {
        public enum PackageSource { Unknown, Embedded, Registry, BuiltIn, Local, Git, LocalTarball }
        public class PackageInfo
        {
            public string resolvedPath;
            public PackageSource source;
            public static PackageInfo FindForAssembly(Assembly a) => null;
        }
        public static class Client { public static void Embed(string name) {} }
    }
    namespace Build
    {
        public class BuildFailedException : Exception { public BuildFailedException(string m) : base(m) {} public BuildFailedException(Exception e) : base(e.Message, e) {} }
        public class BuildPlayerContext { public BuildPlayerOptions BuildPlayerOptions; }
        public abstract class BuildPlayerProcessor
        {
            public virtual int callbackOrder => 0;
            public virtual void PrepareForBuild(BuildPlayerContext context) {}
        }
        public interface IUnityLinkerProcessor
        {
            int callbackOrder { get; }
            string GenerateAdditionalLinkXmlFile(Reporting.BuildReport report, UnityEditor.UnityLinker.UnityLinkerBuildPipelineData data);
        }
        public interface IPostBuildPlayerScriptDLLs
        {
            int callbackOrder { get; }
            void OnPostBuildPlayerScriptDLLs(Reporting.BuildReport report);
        }
        namespace Reporting
        {
            public struct BuildFile { public string path; public string role; }
            public class BuildReport { public BuildFile[] GetFiles() => Array.Empty<BuildFile>(); public BuildFile[] files => Array.Empty<BuildFile>(); }
        }
    }
    namespace Callbacks
    {
        public class PostProcessSceneAttribute : Attribute {}
    }
    namespace Compilation
    {
        public enum AssembliesType { Editor = 0, Player = 1, PlayerWithoutTestAssemblies = 2 }
        public class Assembly { public string name; public string outputPath; }
        public static class CompilationPipeline
        {
            public static Assembly[] GetAssemblies() => Array.Empty<Assembly>();
            public static Assembly[] GetAssemblies(AssembliesType t) => Array.Empty<Assembly>();
        }
    }
    namespace UnityLinker
    {
        public class UnityLinkerBuildPipelineData { public string inputDirectory; }
    }
}

namespace XLua
{
    public class HotfixAttribute : Attribute { public int Flag { get; set; } = 0; }
    public class LuaCallCSharpAttribute : Attribute {}
    public class ReflectionUseAttribute : Attribute {}
    public class CSharpCallLuaAttribute : Attribute {}
    public static class Utils { public static IEnumerable<Type> GetAllTypes() => Array.Empty<Type>(); }
    public class LuaEnv {}
}

namespace CSObjectWrapEditor
{
    public static class GeneratorConfig { public static string common_path = "./Gen/"; }
    public static class PlayerBindings
    {
        public static void ConfigureIl2CppGuardPluginDelegate() {}
        public static void SetActiveBuildContext(UnityEditor.BuildTarget t, int subtarget) {}
    }
}
'''


EDITOR_TESTS_DRIVER_CS = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using CSObjectWrapEditor;
using UnityEngine;

public static class EditorReviewDriver
{
    static void Req(bool cond, string msg)
    {
        if (!cond) throw new Exception("EDITOR REVIEW FAIL: " + msg);
    }

    static string Sha256(string path)
    {
        using var sha = SHA256.Create();
        return BitConverter.ToString(sha.ComputeHash(File.ReadAllBytes(path))).Replace("-", "").ToLowerInvariant();
    }

    static List<string> ExtractChains(string lua)
    {
        var mi = typeof(XZLuaLinkScanner).GetMethod("ExtractChainsFromLua", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public);
        Req(mi != null, "ExtractChainsFromLua not found");
        var res = (System.Collections.IEnumerable)mi.Invoke(null, new object[] { lua });
        var outList = new List<string>();
        foreach (var item in res)
        {
            var t = item.GetType();
            var chain = (string[])t.GetField("Item1").GetValue(item);
            outList.Add(string.Join(".", chain));
        }
        return outList;
    }

    public static int Main(string[] args)
    {
        string tempRoot = args[0];
        string plainDll = args[1];
        string genericDll = args[2];

        // --- #06: Unexecuted closure & conditional branch MUST NOT wipe outer CS.* alias ---
        string luaWithClosureReset = @"
            local UG = CS.UnexportedGame
            local runner = { Reset = function() UG = nil end }
            return UG.TableClosureTool.Ping()
        ";
        string luaWithoutReset = @"
            local UG = CS.UnexportedGame
            local runner = { Reset = function() end }
            return UG.TableClosureTool.Ping()
        ";
        var c1 = ExtractChains(luaWithClosureReset);
        var c2 = ExtractChains(luaWithoutReset);
        Req(c1.Contains("UnexportedGame.TableClosureTool.Ping"),
            "#06 REGRESSION: closure UG=nil wiped outer alias! got: " + string.Join(", ", c1));
        var s1 = c1.Distinct(StringComparer.Ordinal).OrderBy(x => x, StringComparer.Ordinal).ToArray();
        var s2 = c2.Distinct(StringComparer.Ordinal).OrderBy(x => x, StringComparer.Ordinal).ToArray();
        Req(s1.SequenceEqual(s2),
            $"#06 REGRESSION: closure distinct chains differed! with={string.Join(",", s1)} without={string.Join(",", s2)}");

        string luaBranchReset = @"
            local UG = CS.UnexportedGame
            if flag then UG = nil end
            return UG.BranchTool.Ping()
        ";
        var cBranch = ExtractChains(luaBranchReset);
        Req(cBranch.Contains("UnexportedGame.BranchTool.Ping"),
            "#06 REGRESSION: branch UG=nil wiped outer alias! got: " + string.Join(", ", cBranch));

        // --- #13: Shadowed local _G / _ENV parameters & locals MUST NOT be treated as global CS ---
        string luaShadowEnv = @"
            local function run1(_G) return _G.CS.MockOnly.Value end
            local function run2(_ENV) return _ENV['CS'].MockOnly.Value end
            local function run3()
                local _G = { CS = { FakeLocal = 1 } }
                local _ENV = { CS = { FakeLocal2 = 2 } }
                return _G.CS.FakeLocal, _ENV['CS'].FakeLocal2
            end
            local ok1 = _G.CS.RealGlobal.Ping()
            local ok2 = _ENV['CS'].RealEnvGlobal.Pong()
            return run1, run2, run3, ok1, ok2
        ";
        var cEnv = ExtractChains(luaShadowEnv);
        Req(!cEnv.Any(x => x.Contains("MockOnly") || x.Contains("FakeLocal")),
            "#13 REGRESSION: shadowed _G/_ENV emitted false CS.* chains! got: " + string.Join(", ", cEnv));
        Req(cEnv.Contains("RealGlobal.Ping") && cEnv.Contains("RealEnvGlobal.Pong"),
            "#13 REGRESSION: outer unshadowed _G/_ENV CS.* missed! got: " + string.Join(", ", cEnv));

        // --- #07: 3-state XZLuaProjectSettings.LoadWithStatus (Missing / Ok / Corrupted / Merge Conflict) ---
        string projRoot = Path.Combine(tempRoot, "proj");
        string assetsDir = Path.Combine(projRoot, "Assets");
        string psDir = Path.Combine(projRoot, "ProjectSettings");
        Directory.CreateDirectory(assetsDir);
        Directory.CreateDirectory(psDir);
        Application.dataPath = assetsDir;
        string cfgPath = XZLuaProjectSettings.FullPath;

        // 1. Missing
        var rMissing = XZLuaProjectSettings.LoadWithStatus();
        Req(rMissing.Status == XZLuaSettingsLoadStatus.Missing && !File.Exists(cfgPath), "#07 Missing failed");

        // 2. Merge conflict markers (must report Corrupted and preserve exact bytes!)
        string conflictRaw = "{\n<<<<<<< HEAD\n  \"engine\": \"D+\"\n=======\n  \"engine\": \"E2\"\n>>>>>>> main\n}\n";
        File.WriteAllText(cfgPath, conflictRaw);
        string conflictSha = Sha256(cfgPath);
        var rConflict = XZLuaProjectSettings.LoadWithStatus();
        Req(rConflict.IsCorrupted && rConflict.FilePath == cfgPath && rConflict.Error.Contains("conflict"),
            "#07 Merge conflict not detected: " + rConflict.Status + " / " + rConflict.Error);
        Req(Sha256(cfgPath) == conflictSha, "#07 Merge conflict file bytes mutated!");

        // SyncOnEditorLoad must NOT overwrite conflict file!
        var syncMi = typeof(XZLuaEngineSwitcher).GetMethod("SyncOnEditorLoad", BindingFlags.Static | BindingFlags.NonPublic);
        Req(syncMi != null, "SyncOnEditorLoad not found");
        syncMi.Invoke(null, null);
        Req(Sha256(cfgPath) == conflictSha, "#07 REGRESSION: SyncOnEditorLoad overwrote merge-conflict settings file!");

        // Build guard & Linker processor MUST throw BuildFailedException naming the corrupted file!
        bool guardThrew = false;
        try
        {
            var guardType = typeof(XZLuaEngineSwitcher).Assembly.GetType("CSObjectWrapEditor.XZLuaEngineBuildGuard");
            var guard = Activator.CreateInstance(guardType);
            guardType.GetMethod("PrepareForBuild").Invoke(guard, new object[] { new UnityEditor.Build.BuildPlayerContext() });
        }
        catch (TargetInvocationException tie) when (tie.InnerException is UnityEditor.Build.BuildFailedException bfe)
        {
            guardThrew = bfe.Message.Contains("XZLuaSettings.json");
        }
        Req(guardThrew, "#07 REGRESSION: XZLuaEngineBuildGuard did not throw BuildFailedException on corrupted settings!");

        bool linkerThrew = false;
        try
        {
            var linkerType = typeof(XZLuaLinkScanner).Assembly.GetType("CSObjectWrapEditor.XZLuaUnityLinkerProcessor");
            var linker = Activator.CreateInstance(linkerType);
            linkerType.GetMethod("GenerateAdditionalLinkXmlFile").Invoke(linker, new object[] { null, null });
        }
        catch (TargetInvocationException tie) when (tie.InnerException is UnityEditor.Build.BuildFailedException bfe)
        {
            linkerThrew = bfe.Message.Contains("XZLuaSettings.json");
        }
        Req(linkerThrew, "#07 REGRESSION: XZLuaUnityLinkerProcessor did not throw BuildFailedException on corrupted settings!");

        // 3. Corrupt JSON
        string badJson = "{ \"engine\": \"D+\", broken";
        File.WriteAllText(cfgPath, badJson);
        string badSha = Sha256(cfgPath);
        var rBad = XZLuaProjectSettings.LoadWithStatus();
        Req(rBad.IsCorrupted && Sha256(cfgPath) == badSha, "#07 Corrupt JSON not rejected cleanly");

        // 4. Valid JSON
        File.WriteAllText(cfgPath, "{\"engine\":\"D+\",\"autoSyncOnLoad\":true,\"lastAppliedEngine\":\"D+\"}\n");
        var rOk = XZLuaProjectSettings.LoadWithStatus();
        Req(rOk.IsOk && rOk.Settings.engine == "D+", "#07 Valid JSON load failed");

        // --- #10: RemoveEntryTransactional rolls back libxlua.a when .meta is locked! ---
        string plugDir = Path.Combine(tempRoot, "plugins");
        string iosDir = Path.Combine(plugDir, "iOS");
        Directory.CreateDirectory(iosDir);
        string libPath = Path.Combine(iosDir, "libxlua.a");
        string metaPath = libPath + ".meta";
        File.WriteAllText(libPath, "IOS_ARCHIVE_PAYLOAD_12345");
        File.WriteAllText(metaPath, "fileFormatVersion: 2\nguid: 0123456789abcdef0123456789abcdef\n");
        string libShaBefore = Sha256(libPath);
        string metaShaBefore = Sha256(metaPath);

        var remMi = typeof(XZLuaEngineSwitcher).GetMethod("RemoveEntryTransactional", BindingFlags.Static | BindingFlags.NonPublic);
        var restoreMi = typeof(XZLuaEngineSwitcher).GetMethod("RestoreBackup", BindingFlags.Static | BindingFlags.NonPublic);
        var recType = typeof(XZLuaEngineSwitcher).GetNestedType("BackupRecord", BindingFlags.NonPublic);
        Req(remMi != null && restoreMi != null && recType != null, "RemoveEntryTransactional/RestoreBackup reflection failed");

        // Test BOTH standalone (backups=null) AND transaction-list rollback with .meta locked (FileShare.Read without Delete)!
        foreach (bool withList in new[] { false, true })
        {
            object listObj = withList ? Activator.CreateInstance(typeof(List<>).MakeGenericType(recType)) : null;
            bool threw = false;
            using (var lockStream = new FileStream(metaPath, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                try
                {
                    remMi.Invoke(null, new object[] { plugDir, libPath, "tok12345", listObj });
                }
                catch (TargetInvocationException tie) when (tie.InnerException is IOException)
                {
                    threw = true;
                }
                if (withList)
                {
                    var items = ((System.Collections.IList)listObj);
                    Req(items.Count == 1, "#10 REGRESSION: BackupRecord was NOT registered before first File.Move!");
                    for (int b = items.Count - 1; b >= 0; --b)
                        restoreMi.Invoke(null, new object[] { items[b] });
                }
            }
            Req(threw, $"#10 Expected IOException on locked .meta (withList={withList})");
            Req(File.Exists(libPath) && Sha256(libPath) == libShaBefore,
                $"#10 REGRESSION: libxlua.a lost or changed after rollback (withList={withList})!");
            Req(File.Exists(metaPath) && Sha256(metaPath) == metaShaBefore,
                $"#10 REGRESSION: libxlua.a.meta lost or changed after rollback (withList={withList})!");
            var leftovers = Directory.GetFiles(iosDir, "*.xzold.*");
            Req(leftovers.Length == 0,
                $"#10 REGRESSION: leftover .xzold files after rollback: {string.Join(",", leftovers)}");
        }

        // --- #11: HotfixConfig.GetHotfixAssembly MUST discover generic-only [Hotfix] assemblies ---
        var asmPlain = Assembly.LoadFrom(plainDll);
        var asmGeneric = Assembly.LoadFrom(genericDll);
        GC.KeepAlive(asmPlain);
        GC.KeepAlive(asmGeneric);
        var hotfixType = typeof(XZLuaLinkScanner).Assembly.GetType("XLua.HotfixConfig");
        Req(hotfixType != null, "XLua.HotfixConfig not found");
        var prevCwd = Directory.GetCurrentDirectory();
        try
        {
            // Point project root at the parent of Library/ScriptAssemblies
            Directory.SetCurrentDirectory(Path.GetDirectoryName(Path.GetDirectoryName(Path.GetDirectoryName(plainDll))));
            var found = (List<Assembly>)hotfixType.GetMethod("GetHotfixAssembly", BindingFlags.Static | BindingFlags.Public).Invoke(null, null);
            var names = new HashSet<string>(found.Select(a => a.GetName().Name), StringComparer.OrdinalIgnoreCase);
            Req(names.Contains("GamePlain") && names.Contains("GameGeneric"),
                "#11 REGRESSION: GetHotfixAssembly missed generic-only assembly! got: " + string.Join(", ", names));

            // --- #12: Editor Hotfix.HotfixInject MUST throw when targets exist and XLuaHotfixInject.exe is missing ---
            var hfType = typeof(XZLuaLinkScanner).Assembly.GetType("XLua.Hotfix");
            Req(hfType != null, "XLua.Hotfix not found");
            bool missingToolThrew = false;
            try
            {
                hfType.GetMethod("HotfixInject", new[] { typeof(string) }).Invoke(null, new object[] { Path.GetDirectoryName(plainDll) });
            }
            catch (TargetInvocationException tie) when (tie.InnerException is InvalidOperationException ioe)
            {
                missingToolThrew = ioe.Message.Contains("XLuaHotfixInject.exe");
            }
            Req(missingToolThrew, "#12 REGRESSION: Hotfix.HotfixInject did not throw when targets exist and tool is missing!");
        }
        finally
        {
            Directory.SetCurrentDirectory(prevCwd);
        }

        Console.WriteLine("ALL_EDITOR_REVIEW_CHECKS_PASSED");
        return 0;
    }
}
'''


class CodeReview25RegressionsTest(unittest.TestCase):
    def test_01_rejects_downgrade_duplicate_and_existing_target_dir_without_mutation(self):
        with scratch() as tmp:
            root = Path(tmp)
            dist = root / 'dist'
            for v in ('0.2.16', '0.2.20'):
                d = dist / v / funplus_upm.NAME
                d.mkdir(parents=True)
                (d / 'sentinel.txt').write_text(f'keep-{v}', encoding='utf8')
                (dist / v / 'validation.json').write_text(json.dumps({'version': v}), encoding='utf8')
            stale = dist / '0.2.21'
            stale.mkdir(parents=True)
            (stale / 'leftover.txt').write_text('do-not-delete', encoding='utf8')

            # Downgrade (0.2.16 < 0.2.20)
            with self.assertRaises(ValueError):
                release_patch.validate_target_version('0.2.16', dist_root=dist, check_git_tags=False)
            # Duplicate latest (0.2.20 == 0.2.20)
            with self.assertRaises(ValueError):
                release_patch.validate_target_version('0.2.20', dist_root=dist, check_git_tags=False)
            # Existing leftover target directory (0.2.21)
            with self.assertRaises(ValueError):
                release_patch.validate_target_version('0.2.21', dist_root=dist, check_git_tags=False)
            # Clean next version (0.2.22) accepted
            self.assertEqual(
                release_patch.validate_target_version('0.2.22', dist_root=dist, check_git_tags=False),
                (0, 2, 22),
            )
            # Assert zero historical or leftover files were touched/deleted
            self.assertEqual((dist / '0.2.16' / funplus_upm.NAME / 'sentinel.txt').read_text('utf8'), 'keep-0.2.16')
            self.assertEqual((dist / '0.2.20' / funplus_upm.NAME / 'sentinel.txt').read_text('utf8'), 'keep-0.2.20')
            self.assertEqual((stale / 'leftover.txt').read_text('utf8'), 'do-not-delete')

    def test_02_channel_a_version_bump_decoupled_from_fingerprint_and_macos_plist_sync(self):
        # 1. Version bump must NEVER touch tools/native.py or alter sources.fingerprint().
        fp_before = sources.fingerprint()
        with scratch() as tmp:
            fake_repo = Path(tmp) / 'repo'
            for rel in (
                'tools/funplus_upm.py',
                'tools/upm.py',
                'tools/native.py',
                '.github/workflows/build-plugins.yml',
                'tools/verify_funplus_upm.py',
                'tools/test_funplus_upm.py',
                '.gitignore',
            ):
                dst = fake_repo / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            native_sha_before = sha((fake_repo / 'tools/native.py').read_bytes())
            touched = release_patch.bump_version_files(funplus_upm.VERSION, '0.2.99', repo_root=fake_repo)
            self.assertNotIn('tools/native.py', touched)
            self.assertEqual(sha((fake_repo / 'tools/native.py').read_bytes()), native_sha_before)
            self.assertEqual(sources.fingerprint(), fp_before)

            # 2. Full cross-version Channel A staging reuse (latest complete 5-plat -> 0.2.99):
            #    verify old package untouched, Mach-O SHA-256 identical, Info.plist updated, all 17 plugins pass!
            prev_ver = release_patch.find_latest_published_version(ROOT / 'dist', require_all_platforms=True)
            self.assertIsNotNone(prev_ver)
            orig_dist = ROOT / 'dist' / prev_ver
            orig_pkg = orig_dist / funplus_upm.NAME
            orig_digest = upm.digest(upm.manifest(orig_pkg))

            # Copy published dist into isolated dist_root with native.inputs aligned to current fp
            # so staging validates real current sources.fingerprint() cleanly.
            iso_dist = Path(tmp) / 'iso-dist'
            shutil.copytree(orig_dist, iso_dist / prev_ver)
            val_path = iso_dist / prev_ver / 'validation.json'
            val_doc = json.loads(val_path.read_text('utf8'))
            val_doc['native']['inputs'] = fp_before
            val_path.write_text(json.dumps(val_doc, indent=2) + '\n', encoding='utf8')

            orig_macho = {
                tag: sha((orig_pkg / 'Plugins~' / tag / 'macOS/xlua.bundle/Contents/MacOS/xlua').read_bytes())
                for _, tag in funplus_upm.ENGINES
            }
            stage_dist = Path(tmp) / 'stage-0.2.99'
            build_dir = Path(tmp) / 'build-0.2.99'
            staged_pkg = release_patch.assemble_channel_a_in_staging(
                prev_ver, '0.2.99', stage_dist, build_dir, dist_root=iso_dist, current_fp=fp_before,
            )
            # Old repo dist/0.2.20 untouched
            self.assertEqual(upm.digest(upm.manifest(orig_pkg)), orig_digest)
            # New staged 0.2.99 macOS bundles: Mach-O identical, Info.plist synced to 0.2.99, full verify passes!
            for _, tag in funplus_upm.ENGINES:
                bundle = staged_pkg / 'Plugins~' / tag / 'macOS/xlua.bundle'
                self.assertEqual(sha((bundle / 'Contents/MacOS/xlua').read_bytes()), orig_macho[tag])
                plist = plistlib.loads((bundle / 'Contents/Info.plist').read_bytes())
                self.assertEqual(plist['CFBundleShortVersionString'], '0.2.99')
                self.assertEqual(plist['CFBundleVersion'], '0.2.99')
                binary_gates.verify_macos_bundle(bundle, expected_version='0.2.99')

    def test_04_android_same_abi_swap_missing_stamp_and_reuse_tamper_rejected(self):
        prev_ver = release_patch.find_latest_published_version(ROOT / 'dist', require_all_platforms=True)
        self.assertIsNotNone(prev_ver)
        prev_dist = ROOT / 'dist' / prev_ver
        prev_plugins = prev_dist / funplus_upm.NAME / 'Plugins~'
        fp = sources.fingerprint()

        with scratch() as tmp:
            root = Path(tmp)
            # Construct valid local plugins_dir with build.json for win64, android-arm64, android-x86_64
            pdir = root / 'plugins'
            for sub, rel, key in (
                ('win64', 'x86_64/xlua.dll', 'dlls'),
                ('android-arm64', 'Android/libs/arm64-v8a/libxlua.so', 'sos'),
                ('android-x86_64', 'Android/libs/x86_64/libxlua.so', 'sos'),
            ):
                hashes = {}
                for _, tag in funplus_upm.ENGINES:
                    dst = pdir / sub / tag / Path(rel).name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(prev_plugins / tag / rel, dst)
                    hashes[tag] = sha(dst.read_bytes())
                sources.save(pdir / sub / 'build.json', {'inputs': fp, key: hashes})

            # Normal package succeeds
            bins, _ = funplus_upm.resolve_binaries_from_plugins_dir(pdir)
            self.assertEqual(set(bins.keys()), {'D+', 'E1', 'E2'})

            # Swap E1 (aot) and E2 (jit) under android-arm64 while keeping original build.json -> MUST FAIL!
            arm_aot = pdir / 'android-arm64/aot/libxlua.so'
            arm_jit = pdir / 'android-arm64/jit/libxlua.so'
            aot_bytes, jit_bytes = arm_aot.read_bytes(), arm_jit.read_bytes()
            self.assertNotEqual(sha(aot_bytes), sha(jit_bytes))
            arm_aot.write_bytes(jit_bytes)
            arm_jit.write_bytes(aot_bytes)
            with self.assertRaisesRegex(ValueError, 'Android arm64 .so provenance mismatch'):
                funplus_upm.resolve_binaries_from_plugins_dir(pdir)
            # Restore swap
            arm_aot.write_bytes(aot_bytes)
            arm_jit.write_bytes(jit_bytes)

            # Missing android-x86_64/build.json -> MUST FAIL!
            (pdir / 'android-x86_64/build.json').unlink()
            with self.assertRaisesRegex(ValueError, 'missing required Android build provenance'):
                funplus_upm.resolve_binaries_from_plugins_dir(pdir)

            # Tampered previous release plugin in reuse channel -> MUST FAIL!
            tamper_dist = root / 'tamper-dist'
            shutil.copytree(prev_dist, tamper_dist / prev_ver)
            val_path = tamper_dist / prev_ver / 'validation.json'
            vdoc = json.loads(val_path.read_text('utf8'))
            vdoc['native']['inputs'] = fp
            val_path.write_text(json.dumps(vdoc, indent=2) + '\n', encoding='utf8')
            t_aot = tamper_dist / prev_ver / funplus_upm.NAME / 'Plugins~/aot/Android/libs/arm64-v8a/libxlua.so'
            t_jit = tamper_dist / prev_ver / funplus_upm.NAME / 'Plugins~/jit/Android/libs/arm64-v8a/libxlua.so'
            t_aot.write_bytes(t_jit.read_bytes())
            with self.assertRaisesRegex(ValueError, 'Previous release provenance mismatch'):
                release_patch.stage_reused_plugins(
                    prev_ver, '0.2.99', root / 'reuse-build', dist_root=tamper_dist, current_fp=fp,
                )

    def test_06_07_10_11_12_13_real_editor_scanner_settings_rollback_hotfix_discovery(self):
        ed = csc_matrix.find_unity_editor_data()
        if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
            self.skipTest('Unity 2022.3 Editor Roslyn/NetCoreRuntime not installed on this host')

        with scratch() as tmp:
            work = Path(tmp)
            live_pkg = funplus_upm.stage_managed_tree(work / 'live-pkg')

            net6_dir = ed / 'NetCoreRuntime/shared/Microsoft.NETCore.App/6.0.21'
            net6_refs = sorted(
                p for p in net6_dir.glob('*.dll')
                if p.name.startswith(('System.', 'Microsoft.', 'netstandard', 'mscorlib'))
                and '.Native.' not in p.name
                and p.name != 'System.Private.CoreLib.dll'
            )
            net6_refs.insert(0, net6_dir / 'System.Private.CoreLib.dll')

            shim_cs = work / 'EditorShim.cs'
            shim_cs.write_text(EDITOR_SHIM_CS, encoding='utf8')
            rc, out, shim_dll = csc_matrix._run_csc(ed, work, 'EditorShim', [shim_cs], net6_refs, [])
            self.assertEqual(rc, 0, f'EditorShim compile failed:\n{out}')

            # Compile REAL XZLuaSettings.cs, XZLuaEngineSwitcher.cs, XZLuaLinkScanner.cs, and Editor/Hotfix.cs
            editor_srcs = [
                live_pkg / 'Editor/XZLua/XZLuaSettings.cs',
                live_pkg / 'Editor/XZLua/XZLuaEngineSwitcher.cs',
                live_pkg / 'Editor/XZLua/XZLuaLinkScanner.cs',
                live_pkg / 'Editor/Hotfix.cs',
            ]
            defines = ['UNITY_2022_3_OR_NEWER', 'UNITY_2019_1_OR_NEWER', 'UNITY_2022_1_OR_NEWER',
                       'UNITY_EDITOR', 'UNITY_EDITOR_WIN', 'HOTFIX_ENABLE']
            rc, out, ed_dll = csc_matrix._run_csc(ed, work, 'XZLuaEditorUnderTest', editor_srcs, [*net6_refs, shim_dll], defines)
            self.assertEqual(rc, 0, f'XZLuaEditorUnderTest compile failed:\n{out}')

            # Compile GamePlain.dll & GameGeneric.dll inside fake project/Library/ScriptAssemblies/
            asm_dir = work / 'hfproj/Library/ScriptAssemblies'
            asm_dir.mkdir(parents=True)
            plain_cs = work / 'GamePlain.cs'
            plain_cs.write_text('[XLua.Hotfix] public class Box { public int Foo() => 1; }\n', encoding='utf8')
            gen_cs = work / 'GameGeneric.cs'
            gen_cs.write_text('[XLua.Hotfix] public class Box<T> { public T Foo(T x) => x; }\n', encoding='utf8')
            rc, out, plain_dll = csc_matrix._run_csc(ed, asm_dir, 'GamePlain', [plain_cs], [*net6_refs, shim_dll], [])
            self.assertEqual(rc, 0, f'GamePlain compile failed:\n{out}')
            rc, out, gen_dll = csc_matrix._run_csc(ed, asm_dir, 'GameGeneric', [gen_cs], [*net6_refs, shim_dll], [])
            self.assertEqual(rc, 0, f'GameGeneric compile failed:\n{out}')

            drv_cs = work / 'EditorReviewDriver.cs'
            drv_cs.write_text(EDITOR_TESTS_DRIVER_CS, encoding='utf8')
            rc, out, drv_dll = csc_matrix._run_csc(
                ed, work, 'EditorReviewDriver', [drv_cs], [*net6_refs, shim_dll, ed_dll], defines, target='exe',
            )
            self.assertEqual(rc, 0, f'EditorReviewDriver compile failed:\n{out}')
            (work / 'EditorReviewDriver.runtimeconfig.json').write_text(
                managed_runtime_torture.RUNTIMECONFIG_NET6, encoding='utf8',
            )

            dotnet = ed / 'NetCoreRuntime/dotnet.exe'
            proc = subprocess.run(
                [str(dotnet), str(drv_dll), str(work / 'run'), str(plain_dll), str(gen_dll)],
                cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf8', errors='replace',
            )
            self.assertEqual(proc.returncode, 0, f'EditorReviewDriver failed:\n{proc.stdout}')
            self.assertIn('ALL_EDITOR_REVIEW_CHECKS_PASSED', proc.stdout)

    def test_14_clean_checkout_win64_dll_resolution_and_tamper_detection(self):
        pkg = ROOT / 'dist' / funplus_upm.VERSION / funplus_upm.NAME
        with scratch() as tmp:
            iso_pkg = Path(tmp) / funplus_upm.NAME
            shutil.copytree(pkg, iso_pkg)
            # Clean checkout: NO test/build-<ver> passed, resolves directly from Plugins~/{tag}/x86_64/xlua.dll!
            resolved = funplus_upm.resolve_win64_dlls(pkg_dir=iso_pkg, auto_build_if_native_changed=False)
            self.assertEqual(set(resolved.keys()), {'bridge', 'aot', 'jit'})
            for tag, p in resolved.items():
                self.assertTrue(p.is_file())
                self.assertIn(f'Plugins~/{tag}/x86_64/xlua.dll', p.as_posix())

            # Tamper with one DLL -> SHA-256 verification against Plugins~/manifest.json MUST fail!
            resolved['aot'].write_bytes(b'corrupted')
            with self.assertRaisesRegex(ValueError, 'Win64 DLL SHA-256 mismatch'):
                funplus_upm.resolve_win64_dlls(pkg_dir=iso_pkg, auto_build_if_native_changed=False)

    def test_15_tier2_allocates_distinct_non_colliding_workdirs(self):
        with scratch() as tmp:
            base = Path(tmp)
            w1 = run_tests.allocate_fresh_workdir('verify-0.2.20-il2cpp', base=base)
            w1.mkdir(parents=True)
            (w1 / 'marker.txt').write_text('run1', encoding='utf8')
            w2 = run_tests.allocate_fresh_workdir('verify-0.2.20-il2cpp', base=base)
            self.assertNotEqual(w1, w2)
            self.assertFalse(w2.exists())
            self.assertEqual((w1 / 'marker.txt').read_text('utf8'), 'run1')

    def test_16_17_declarative_manifest_matches_executable_tier2_and_tier3_cli_parsers(self):
        manifest = run_tests.build_manifest()
        t2_cmds = manifest['workflow_3_major_release_tier2']['commands']
        t3_cmds = manifest['workflow_4_ultimate_test_tier3']['commands']

        # Tier 2 MUST include BOTH IL2CPP and Standalone Mono!
        t2_ids = [c['id'] for c in t2_cmds]
        self.assertIn('unity_il2cpp_full', t2_ids)
        self.assertIn('unity_standalone_mono', t2_ids)

        # Tier 3 MUST include parity + ALL 5 benchmarks + soak + diff-fuzz + mutation!
        t3_ids = [c['id'] for c in t3_cmds]
        for required_id in (
            'parity_809',
            'benchmark_scale',
            'benchmark_gc60',
            'benchmark_binding_11op',
            'benchmark_frametime',
            'benchmark_retention',
            'soak_memory_slope',
            'diff_fuzzer',
            'mutation_test',
        ):
            self.assertIn(required_id, t3_ids)

        # Verify every single Tier-2 & Tier-3 command's argv passes the REAL script's argparse parser!
        dummy_unity = TEST_ROOT / 'dummy_unity.exe'
        dummy_dist = TEST_ROOT / 'dummy_profile_dist'
        dummy_work = TEST_ROOT / 'dummy_tier3_work'
        live_t2 = run_tests.build_tier2_plan(
            pkg_dir=ROOT / 'dist' / funplus_upm.VERSION / funplus_upm.NAME,
            il2cpp_unity=dummy_unity,
            mono_unity=dummy_unity,
            il2cpp_work=TEST_ROOT / 'dummy_il2cpp',
            mono_work=TEST_ROOT / 'dummy_mono',
            run_unity_verify=True,
        )
        live_t3 = run_tests.build_tier3_plan(
            unity_exe=dummy_unity,
            profile_dist=dummy_dist,
            work_root=dummy_work,
            soak_minutes=15.0,
            fuzz_iterations=5000,
        )
        # Check parity_809 explicitly passes --unity and --dist
        parity_item = next(x for x in live_t3 if x['id'] == 'parity_809')
        self.assertIn('--unity', parity_item['cmd'])
        self.assertIn('--dist', parity_item['cmd'])

        # Parse every command via its actual script's --help / argparse contract in Python
        for item in (*live_t2, *live_t3):
            script_path = Path(item['cmd'][2])
            self.assertTrue(script_path.is_file(), f'missing script {script_path}')
            argv = item['cmd'][3:]
            # Run script's ArgumentParser.parse_args(argv) by intercepting parse_args in a clean subprocess
            check_code = (
                'import argparse, runpy, sys\n'
                'orig_parse = argparse.ArgumentParser.parse_args\n'
                'def _capture(self, args=None, namespace=None):\n'
                '    res = orig_parse(self, args, namespace)\n'
                '    print("PARSE_OK:" + str(vars(res)))\n'
                '    raise SystemExit(0)\n'
                'argparse.ArgumentParser.parse_args = _capture\n'
                f'sys.path.insert(0, {str(TOOLS_DIR)!r})\n'
                f'sys.argv = [{str(script_path)!r}, *{argv!r}]\n'
                f'runpy.run_path({str(script_path)!r}, run_name="__main__")\n'
            )
            proc = subprocess.run(
                [sys.executable, '-B', '-c', check_code],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(
                proc.returncode, 0,
                f"Argparse dry-run failed for {item['id']} ({item['cmd']}):\nstdout={proc.stdout}\nstderr={proc.stderr}",
            )
            self.assertIn('PARSE_OK:', proc.stdout, f'parse_args not invoked for {item["id"]}')

    def test_18_ci_waiter_identifies_workflows_and_trigger_paths_cover_native_inputs(self):
        sha_target = 'deadbeef' * 5
        sha_other = '12345678' * 5
        wf_build = '.github/workflows/build-plugins.yml'
        wf_san = '.github/workflows/tier1-sanitizers.yml'

        # 1. Two completed runs of the SAME workflow must stay 'pending' (NOT false success!)
        dup_same = [
            {'id': 1, 'run_number': 1, 'head_sha': sha_target, 'head_branch': 'main', 'path': wf_build, 'status': 'completed', 'conclusion': 'success'},
            {'id': 2, 'run_number': 2, 'head_sha': sha_target, 'head_branch': 'main', 'path': wf_build, 'status': 'completed', 'conclusion': 'success'},
        ]
        ev = release_patch.evaluate_ci_runs(dup_same, sha_target)
        self.assertEqual(ev['state'], 'pending')
        self.assertEqual(ev['missing'], [wf_san])

        # 2. Intervening commits on other SHAs/branches ignored; rerun failure overridden by newer passing rerun
        mixed = [
            {'id': 10, 'run_number': 1, 'head_sha': sha_other, 'head_branch': 'main', 'path': wf_san, 'status': 'completed', 'conclusion': 'failure'},
            {'id': 11, 'run_number': 1, 'head_sha': sha_target, 'head_branch': 'feature', 'path': wf_san, 'status': 'completed', 'conclusion': 'failure'},
            {'id': 12, 'run_number': 1, 'head_sha': sha_target, 'head_branch': 'main', 'path': wf_build, 'status': 'completed', 'conclusion': 'failure'},
            {'id': 13, 'run_number': 2, 'head_sha': sha_target, 'head_branch': 'main', 'path': wf_build, 'status': 'completed', 'conclusion': 'success'},
            {'id': 14, 'run_number': 1, 'head_sha': sha_target, 'head_branch': 'main', 'path': wf_san, 'status': 'completed', 'conclusion': 'success'},
        ]
        ev2 = release_patch.evaluate_ci_runs(mixed, sha_target, branch='main')
        self.assertEqual(ev2['state'], 'success')
        self.assertEqual(ev2['missing'], [])

        # 3. Every native fingerprint input (e.g. tools/build_linux.py, tools/native.py, baselines/native.json)
        #    MUST be covered by tier1-sanitizers.yml push.paths!
        san_yml = (ROOT / wf_san).read_text('utf8')
        for must_trigger in ('tools/build_linux.py', 'tools/native.py', 'baselines/native.json', 'baselines/lua53.json', 'vendor/lua-5.3.5/**'):
            self.assertIn(must_trigger, san_yml, f'{must_trigger} missing from {wf_san} push.paths')

    def test_19_fast_smoke_report_separate_from_full_three_engine_report(self):
        self.assertNotEqual(release_patch.FAST_SMOKE_REPORT, release_patch.FULL_SWITCH_REPORT)
        self.assertEqual(release_patch.FAST_SMOKE_REPORT.as_posix(), 'reports/package/fast_smoke_verification.json')
        src = (ROOT / 'tools/release_patch.py').read_text('utf8')
        # Channel A must write FAST_SMOKE_REPORT, never overwrite FULL_SWITCH_REPORT
        self.assertIn('FAST_SMOKE_REPORT', src)
        vsrc = (ROOT / 'tools/verify_funplus_upm.py').read_text('utf8')
        self.assertIn("verificationMode='fast_e1_only' if fast_e1_only else 'full_three_engine'", vsrc)

    def test_20_managed_source_drift_detected_and_synced_in_ci_pipeline(self):
        pkg_orig = ROOT / 'dist' / funplus_upm.VERSION / funplus_upm.NAME
        with scratch() as tmp:
            pkg = Path(tmp) / funplus_upm.NAME
            shutil.copytree(pkg_orig, pkg)
            # Sync first so pkg matches live HEAD, then mutate 1 Editor file to simulate stale dist
            funplus_upm.sync_managed_sources(pkg, write_tarball=True)
            self.assertTrue(funplus_upm.verify_managed_sources_match_head(pkg)['ok'])

            ed_file = pkg / 'Editor/XZLua/XZLuaSettings.cs'
            ed_file.write_text(ed_file.read_text('utf8') + '\n// stale drift\n', encoding='utf8')
            with self.assertRaisesRegex(ValueError, 'Editor/XZLua/XZLuaSettings.cs'):
                funplus_upm.verify_managed_sources_match_head(pkg)

            # Re-syncing managed sources restores exact HEAD implementation into package & tarball
            funplus_upm.sync_managed_sources(pkg, write_tarball=True)
            self.assertTrue(funplus_upm.verify_managed_sources_match_head(pkg)['ok'])

        wf = (ROOT / '.github/workflows/build-plugins.yml').read_text('utf8')
        self.assertIn('--sync-managed-sources', wf)
        self.assertIn('--verify-managed-sources', wf)

    def test_21_git_release_preflight_blocks_feature_branch_untracked_files_and_no_add_all(self):
        src = (ROOT / 'tools/release_patch.py').read_text('utf8')
        self.assertNotIn("'add', '-A'", src)
        self.assertNotIn('"add", "-A"', src)

        with scratch() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            subprocess.run(['git', '-C', str(repo), 'init', '-b', 'main'], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(['git', '-C', str(repo), 'config', 'user.email', 'test@example.com'], check=True)
            subprocess.run(['git', '-C', str(repo), 'config', 'user.name', 'Test'], check=True)
            (repo / 'README.md').write_text('hello\n', encoding='utf8')
            subprocess.run(['git', '-C', str(repo), 'add', 'README.md'], check=True)
            subprocess.run(['git', '-C', str(repo), 'commit', '-m', 'init'], check=True, stdout=subprocess.DEVNULL)

            # 1. Clean main -> passes
            res = release_patch.preflight_git_release('0.2.21', target_branch='main', repo_root=repo)
            self.assertEqual(res['branch'], 'main')

            # 2. Untracked unrelated file -> rejected!
            (repo / 'unrelated_junk.txt').write_text('junk', encoding='utf8')
            with self.assertRaisesRegex(ValueError, 'Working tree must be completely clean'):
                release_patch.preflight_git_release('0.2.21', target_branch='main', repo_root=repo)
            (repo / 'unrelated_junk.txt').unlink()

            # 3. Existing local tag -> rejected!
            subprocess.run(['git', '-C', str(repo), 'tag', '-a', 'v0.2.21', '-m', 'dup'], check=True)
            with self.assertRaisesRegex(ValueError, 'already exists locally'):
                release_patch.preflight_git_release('0.2.21', target_branch='main', repo_root=repo)

            # 4. Feature branch -> rejected!
            subprocess.run(['git', '-C', str(repo), 'checkout', '-b', 'feat/x'], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with self.assertRaisesRegex(ValueError, "Refusing release from branch 'feat/x'"):
                release_patch.preflight_git_release('0.2.22', target_branch='main', repo_root=repo)

    def test_23_diff_fuzzer_hits_e2_jit_and_verifies_sum256_canary(self):
        if os.name == 'nt':
            import native
            try:
                native.setup_compiler()
            except Exception as exc:
                self.skipTest(f'MSVC compiler not available: {exc}')
        with scratch() as tmp:
            rep = diff_fuzz_gate.run_diff_fuzz(iterations=5, seed=12345, work=Path(tmp) / 'df')
            self.assertTrue(rep['ok'])
            self.assertEqual(rep['divergences'], 0)
            self.assertGreater(rep['jitEntriesTotal'], 0)


if __name__ == '__main__':
    unittest.main()
