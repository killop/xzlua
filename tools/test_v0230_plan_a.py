"""Regression tests for v0.2.30 Plan A deliverables (#20, #21, #22, #25 Win64 flags, #27 xzluac, #30b compat51).

#23 (IntPtr), #24 (IsTableLikeUserdata), #25 (Binding.CallFast), #29 (memory_stats), and #30a (SwapHeap page hooks)
are also verified live across D+/E1/E2 in tools/managed_differential_gate.py and tools/fault_harness.cpp.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import csc_matrix
import funplus_upm
import native
import xzluac
from workdirs import scratch


def _net6_refs(ed: Path) -> list[Path]:
    net6_dir = ed / "NetCoreRuntime/shared/Microsoft.NETCore.App/6.0.21"
    refs = sorted(
        p
        for p in net6_dir.glob("*.dll")
        if p.name.startswith(("System.", "Microsoft.", "netstandard", "mscorlib"))
        and ".Native." not in p.name
        and p.name != "System.Private.CoreLib.dll"
    )
    refs.insert(0, net6_dir / "System.Private.CoreLib.dll")
    return refs


def _write_runtimeconfig(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "runtimeOptions": {
                    "tfm": "net6.0",
                    "framework": {"name": "Microsoft.NETCore.App", "version": "6.0.21"},
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf8",
    )


GAME_TYPES_CS = r"""
using System;
using System.Diagnostics;

namespace WorldXSample
{
    public class ControllerData
    {
        public int RuntimeId;
        public static float RuntimeScale = 1.0f;
        public event Action<int> OnRuntimeGenericInt;

#if UNITY_EDITOR
        public bool PauseOnClientReady;
        public static string EditorDebugTag = "dbg";
        public event Action OnEditorDebug;
        public event Action<PoseMatchEventFrame> OnEditorGenericFrame;
        public void EditorOnlyMethod(int v) { OnEditorDebug?.Invoke(); }
        public int EditorProp { get; set; }
        public int OverloadPing(string s) => s.Length;
#endif

        public int OverloadPing(int x) => x;

#if UNITY_EDITOR_WIN
        public int WinEdField;
#endif
#if UNITY_EDITOR_OSX
        public int OsxEdField;
#endif
#if UNITY_EDITOR_LINUX
        public int LinuxEdField;
#endif
#if UNITY_EDITOR_WIN || UNITY_EDITOR_OSX
        public int WinOrOsxEdField;
#endif

#if !UNITY_EDITOR
        public int PlayerOnlyField;
#else
        public int ElseEditorOnlyField;
#endif

#if UNITY_EDITOR || DEVELOPMENT_BUILD
        public int DevOrEditorField;
#endif

        [Conditional("UNITY_EDITOR")]
        public void ConditionalEditorLog(string msg) {}

        public int RuntimeSum(int a, int b) => a + b;
    }

    public struct Ad09CtorArity
    {
        public int X;
        public Ad09CtorArity(int x) { X = x; }
#if UNITY_EDITOR
        public Ad09CtorArity(int x, int y, int z) { X = x + y + z; }
#endif
    }

    public struct Ad09CtorTypes
    {
        public int X;
        public Ad09CtorTypes(int x, int y, int z) { X = x + y + z; }
#if UNITY_EDITOR
        public Ad09CtorTypes(float x, float y, float z) { X = (int)(x + y + z); }
#endif
    }

#if UNITY_EDITOR
    public class PoseMatchEventFrame
    {
        public int FrameIndex;
        public float Weight;
        public void Reset() { FrameIndex = 0; Weight = 0f; }
    }
#endif
}
"""

SIGGEN_DRIVER_CS = r"""
using System;
using System.IO;
using CSObjectWrapEditor;
using WorldXSample;

public static class SigGen20Driver
{
    public static int Main(string[] args)
    {
        string outDir = args[0];
        string srcRoot = args.Length > 1 ? args[1] : null;
        SignatureGenerator.AdditionalSourceRoots = string.IsNullOrEmpty(srcRoot) ? null : new[] { srcRoot };
        try
        {
            SignatureGenerator.Write(
                new[] { typeof(ControllerData), typeof(PoseMatchEventFrame), typeof(Ad09CtorArity), typeof(Ad09CtorTypes) },
                new[] { typeof(Ad09CtorArity), typeof(Ad09CtorTypes) },
                outDir,
                _ => false,
                _ => false
            );
        }
        finally
        {
            SignatureGenerator.AdditionalSourceRoots = null;
        }
        return 0;
    }
}
"""

SIGGEN_SHIM_CS = r"""
using System;
using System.Collections.Generic;

namespace UnityEngine
{
    public class Object {}
    public static class Debug
    {
        public static void Log(object m) {}
        public static void LogWarning(object m) {}
        public static void LogError(object m) {}
    }
    namespace Scripting
    {
        public class PreserveAttribute : Attribute {}
    }
}

namespace XLua
{
    public static class Utils
    {
        public static IEnumerable<Type> GetAllTypes(bool exclude_generic_definition = true) => Array.Empty<Type>();
    }
    public class ObjectTranslator {}
    public class LuaCSFunction {}
    public abstract class SignatureCalls
    {
        public const int ProtocolVersion = 2;
        public enum Operation { Static, Instance, Field, Event, EventName, Constructor }
        public struct Lookup
        {
            public Operation Kind;
            public Type Owner, A, B, C, D, Result;
            public string Name;
            public bool Writing, Probe, Found;
            public ObjectTranslator Translator;
            public object Accessor, Event, Constructor;
            public Func<object> Factory;
            public System.Reflection.MethodInfo Method;
            public bool Field(string n, bool w) => false;
            public void ManagedField<O, V>(Func<O, V> g, Action<O, V> s) {}
            public void BindField<V>() {}
        }
        protected virtual int Protocol => ProtocolVersion;
        protected abstract void Find(ref Lookup q);
        protected static string TypeKey(Type t) => t.FullName;
        protected static object Getter<O, V>(ObjectTranslator t, Func<O, V> g) => null;
        protected static object Setter<O, V>(ObjectTranslator t, Action<O, V> s) => null;
        protected static object StaticGetter<V>(ObjectTranslator t, Func<V> g) => null;
        protected static object StaticSetter<V>(ObjectTranslator t, Action<V> s) => null;
        protected static object BindEvent<O, A>(System.Reflection.MethodInfo m) => null;
        protected static object Create<A, B, C, R>(ObjectTranslator t, Func<A, B, C, R> c) => null;
        protected static object Procedure<A>() => null;
        protected static object Procedure<A, B>() => null;
        protected static object Procedure<A, B, C>() => null;
        protected static object Function<A, R>() => null;
        protected static object Function<A, B, R>() => null;
        protected static object Function<A, B, C, R>() => null;
    }
}
"""

BUILD_GUARD_21_SHIM_CS = r"""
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
            public static PackageInfo MockResult;
            public static PackageInfo FindForAssembly(Assembly a) => MockResult;
        }
        public static class Client { public static void Embed(string name) {} }
    }
    namespace Build
    {
        public class BuildFailedException : Exception { public BuildFailedException(string m) : base(m) {} }
        public class BuildPlayerContext { public BuildPlayerOptions BuildPlayerOptions; }
        public abstract class BuildPlayerProcessor
        {
            public virtual int callbackOrder => 0;
            public virtual void PrepareForBuild(BuildPlayerContext context) {}
        }
    }
}

namespace CSObjectWrapEditor
{
    public static class PlayerBindings
    {
        public static void ConfigureIl2CppGuardPluginDelegate() {}
        public static void SetActiveBuildContext(UnityEditor.BuildTarget t, int subtarget) {}
    }
}
"""

BUILD_GUARD_21_DRIVER_CS = r"""
using System;
using System.IO;
using System.Reflection;
using CSObjectWrapEditor;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.PackageManager;
using UnityEngine;

public static class Guard21Driver
{
    static void Req(bool c, string m) { if (!c) throw new Exception("GUARD21 FAIL: " + m); }

    static void InvokeGuard(BuildTarget target)
    {
        var t = typeof(XZLuaEngineSwitcher).Assembly.GetType("CSObjectWrapEditor.XZLuaEngineBuildGuard");
        var inst = Activator.CreateInstance(t);
        var ctx = new BuildPlayerContext { BuildPlayerOptions = new BuildPlayerOptions { target = target } };
        try
        {
            t.GetMethod("PrepareForBuild").Invoke(inst, new object[] { ctx });
        }
        catch (TargetInvocationException tie) when (tie.InnerException != null)
        {
            throw tie.InnerException;
        }
    }

    public static int Main(string[] args)
    {
        string projRoot = args[0];
        string assetsDir = Path.Combine(projRoot, "Assets");
        string psDir = Path.Combine(projRoot, "ProjectSettings");
        Directory.CreateDirectory(assetsDir);
        Directory.CreateDirectory(psDir);
        Application.dataPath = assetsDir;
        string cfg = XZLuaProjectSettings.FullPath;

        // Case 1 (#21): Non-UPM source-embedded host (PackageInfo == null) with missing settings -> MUST PASS!
        PackageInfo.MockResult = null;
        Debug.Logs.Clear();
        InvokeGuard(BuildTarget.StandaloneWindows64);
        Req(Debug.Logs.Exists(l => l.Contains("Non-UPM")), "Case 1 did not log Non-UPM bypass");

        // Case 2 (#21 + W^X): Non-UPM host with valid E1 settings -> PASSES; with E2 on iOS -> W^X STILL BLOCKS!
        File.WriteAllText(cfg, "{\"engine\":\"E1\",\"enforceWxGuard\":true}\n");
        InvokeGuard(BuildTarget.iOS);
        File.WriteAllText(cfg, "{\"engine\":\"E2\",\"enforceWxGuard\":true}\n");
        bool wxBlocked = false;
        try { InvokeGuard(BuildTarget.iOS); } catch (BuildFailedException) { wxBlocked = true; }
        Req(wxBlocked, "Case 2 W^X guard failed to block E2 on iOS!");

        // Case 3 (#07): Non-UPM host with CORRUPTED XZLuaSettings.json -> MUST STILL THROW fail-closed!
        File.WriteAllText(cfg, "{ corrupted json");
        bool corruptBlocked = false;
        try { InvokeGuard(BuildTarget.StandaloneWindows64); }
        catch (BuildFailedException ex) { corruptBlocked = ex.Message.Contains("XZLuaSettings.json"); }
        Req(corruptBlocked, "Case 3 corrupted settings did not throw BuildFailedException!");

        // Case 4: Real UPM package (PackageInfo != null) with missing Plugins~/manifest.json -> MUST STILL THROW fail-closed!
        File.WriteAllText(cfg, "{\"engine\":\"E1\",\"enforceWxGuard\":true}\n");
        string brokenUpm = Path.Combine(projRoot, "Packages", "com.funplus.xzlua");
        Directory.CreateDirectory(brokenUpm);
        PackageInfo.MockResult = new PackageInfo { resolvedPath = brokenUpm, source = PackageSource.Embedded };
        bool upmBlocked = false;
        try { InvokeGuard(BuildTarget.StandaloneWindows64); }
        catch (BuildFailedException ex) { upmBlocked = ex.Message.Contains("Plugins~/manifest.json"); }
        Req(upmBlocked, "Case 4 broken UPM package did not fail-closed on missing manifest.json!");

        Console.WriteLine("GUARD21_ALL_PASSED");
        return 0;
    }
}
"""


class PlanAV0230Tests(unittest.TestCase):
    def test_20_signature_generator_wraps_unity_editor_only_types_and_members(self):
        if os.name != "nt":
            self.skipTest("Roslyn .NET 6 compile harness runs on Windows")
        ed = csc_matrix.find_unity_editor_data()
        if ed is None or not (ed / "NetCoreRuntime/dotnet.exe").is_file():
            self.skipTest("Unity Editor .NET 6 runtime not found")
        dotnet = ed / "NetCoreRuntime/dotnet.exe"
        refs = _net6_refs(ed)

        with scratch() as td:
            work = Path(td)
            src_dir = work / "SampleAssets"
            src_dir.mkdir(parents=True)
            game_cs = src_dir / "WorldXSample.cs"
            game_cs.write_text(GAME_TYPES_CS, encoding="utf8")

            shim_cs = work / "Shim.cs"
            shim_cs.write_text(SIGGEN_SHIM_CS, encoding="utf8")

            # Compile sample types WITH UNITY_EDITOR + UNITY_EDITOR_WIN (AD10)
            rc, out, game_ed_dll = csc_matrix._run_csc(
                ed, work, "GameEditorAsm", [game_cs], refs, ["UNITY_EDITOR", "UNITY_EDITOR_WIN"]
            )
            self.assertEqual(rc, 0, f"GameEditorAsm compile failed:\n{out}")

            # Also compile sample types for macOS Unity Editor (UNITY_EDITOR + UNITY_EDITOR_OSX, NO UNITY_EDITOR_WIN)
            rc, out, game_ed_osx_dll = csc_matrix._run_csc(
                ed, work, "GameEditorOsxAsm", [game_cs], refs, ["UNITY_EDITOR", "UNITY_EDITOR_OSX"]
            )
            self.assertEqual(rc, 0, f"GameEditorOsxAsm compile failed:\n{out}")

            # Compile sample types for Development Player (DEVELOPMENT_BUILD, no UNITY_EDITOR)
            rc, out, game_dev_dll = csc_matrix._run_csc(
                ed, work, "GameDevPlayerAsm", [game_cs], refs, ["DEVELOPMENT_BUILD"]
            )
            self.assertEqual(rc, 0, f"GameDevPlayerAsm compile failed:\n{out}")

            # Compile sample types for Release Player (NO UNITY_EDITOR, NO DEVELOPMENT_BUILD)
            rc, out, game_player_dll = csc_matrix._run_csc(
                ed, work, "GamePlayerAsm", [game_cs], refs, []
            )
            self.assertEqual(rc, 0, f"GamePlayerAsm compile failed:\n{out}")

            rc, out, shim_dll = csc_matrix._run_csc(ed, work, "SigShim", [shim_cs], refs, [])
            self.assertEqual(rc, 0, f"SigShim compile failed:\n{out}")

            # Project ZLua CodeWriter and ParamsArrayUtil for SignatureGenerator
            import upstream
            cw_cs = work / "CodeWriter.cs"
            cw_cs.write_bytes(upstream.binding_bytes(upstream.UPSTREAM_ZLUA, upstream.ZWRITER))
            pa_cs = work / "ParamsArrayUtil.cs"
            pa_cs.write_bytes(upstream.binding_bytes(upstream.UPSTREAM_ZLUA, upstream.ZPARAMS))

            drv_cs = work / "SigGen20Driver.cs"
            drv_cs.write_text(SIGGEN_DRIVER_CS, encoding="utf8")
            rc, out, drv_dll = csc_matrix._run_csc(
                ed,
                work,
                "SigGen20Driver",
                [ROOT / "runtime/Editor/SignatureGenerator.cs", cw_cs, pa_cs, drv_cs],
                [*refs, shim_dll, game_ed_dll],
                ["UNITY_EDITOR"],
                target="exe",
            )
            self.assertEqual(rc, 0, f"SigGen20Driver compile failed:\n{out}")
            _write_runtimeconfig(work / "SigGen20Driver.runtimeconfig.json")

            gen_dir = work / "GenOut"
            proc = subprocess.run(
                [str(dotnet), str(drv_dll), str(gen_dir), str(src_dir)],
                cwd=work,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf8",
            )
            self.assertEqual(proc.returncode, 0, f"SigGen20Driver failed:\n{proc.stdout}")

            sig_file = gen_dir / "XZSignatures.g.cs"
            self.assertTrue(sig_file.is_file(), "XZSignatures.g.cs not generated")
            gen_text = sig_file.read_text("utf8")
            self.assertIn("#if UNITY_EDITOR", gen_text)
            self.assertIn("#if UNITY_EDITOR || DEVELOPMENT_BUILD", gen_text)
            self.assertIn("#if UNITY_EDITOR_WIN", gen_text)
            self.assertIn("#if UNITY_EDITOR_WIN || UNITY_EDITOR_OSX", gen_text)
            self.assertIn("PauseOnClientReady", gen_text)
            self.assertIn("PoseMatchEventFrame", gen_text)
            self.assertIn("DevOrEditorField", gen_text)
            self.assertIn("WinEdField", gen_text)
            self.assertIn("Ad09CtorArity", gen_text)
            self.assertIn("Ad09CtorTypes", gen_text)

            # 1. Release Player (neither UNITY_EDITOR nor DEVELOPMENT_BUILD) -> MUST SUCCEED with 0 errors!
            (work / "player_chk").mkdir(parents=True)
            rc_p, out_p, _ = csc_matrix._run_csc(
                ed, work / "player_chk", "GeneratedPlayer", [sig_file], [*refs, shim_dll, game_player_dll], []
            )
            self.assertEqual(rc_p, 0, f"#20/AD09/AD10 REGRESSION: XZSignatures.g.cs failed Release Player compile:\n{out_p}\n{gen_text}")

            # 2. Development Player (DEVELOPMENT_BUILD, no UNITY_EDITOR) -> MUST SUCCEED with 0 errors!
            (work / "dev_chk").mkdir(parents=True)
            rc_d, out_d, _ = csc_matrix._run_csc(
                ed, work / "dev_chk", "GeneratedDevPlayer", [sig_file], [*refs, shim_dll, game_dev_dll], ["DEVELOPMENT_BUILD"]
            )
            self.assertEqual(rc_d, 0, f"#20 REGRESSION: XZSignatures.g.cs failed Dev Player compile:\n{out_d}\n{gen_text}")

            # 3. Unity Editor Win (UNITY_EDITOR + UNITY_EDITOR_WIN) -> MUST SUCCEED with 0 errors!
            (work / "editor_chk").mkdir(parents=True)
            rc_e, out_e, _ = csc_matrix._run_csc(
                ed, work / "editor_chk", "GeneratedEditor", [sig_file], [*refs, shim_dll, game_ed_dll], ["UNITY_EDITOR", "UNITY_EDITOR_WIN"]
            )
            self.assertEqual(rc_e, 0, f"#20 REGRESSION: XZSignatures.g.cs failed Win Editor compile:\n{out_e}\n{gen_text}")

            # 4. Unity Editor macOS (UNITY_EDITOR + UNITY_EDITOR_OSX) -> MUST SUCCEED without WinEdField error!
            (work / "editor_osx_chk").mkdir(parents=True)
            rc_o, out_o, _ = csc_matrix._run_csc(
                ed, work / "editor_osx_chk", "GeneratedEditorOsx", [sig_file], [*refs, shim_dll, game_ed_osx_dll], ["UNITY_EDITOR", "UNITY_EDITOR_OSX"]
            )
            self.assertEqual(rc_o, 0, f"AD10 REGRESSION: XZSignatures.g.cs failed macOS Editor compile:\n{out_o}\n{gen_text}")

            # 5. AD11: Default source discovery with NO AdditionalSourceRoots must discover Library/PackageCache!
            proj = work / "UnityProjAD11"
            (proj / "Assets").mkdir(parents=True)
            (proj / "Packages").mkdir(parents=True)
            (proj / "ProjectSettings").mkdir(parents=True)
            pkg_src = proj / "Library/PackageCache/com.worldx.sample@1.0.0/Runtime"
            pkg_src.mkdir(parents=True)
            (pkg_src / "GameTypes.cs").write_text(GAME_TYPES_CS, encoding="utf8")
            gen_ad11 = proj / "Assets/GenOut"
            proc11 = subprocess.run(
                [str(dotnet), str(drv_dll), str(gen_ad11)],
                cwd=work,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf8",
            )
            self.assertEqual(proc11.returncode, 0, f"AD11 driver failed:\n{proc11.stdout}")
            sig_ad11 = gen_ad11 / "XZSignatures.g.cs"
            self.assertTrue(sig_ad11.is_file())
            (work / "ad11_player_chk").mkdir(parents=True)
            rc_11, out_11, _ = csc_matrix._run_csc(
                ed, work / "ad11_player_chk", "GeneratedPlayerAD11", [sig_ad11], [*refs, shim_dll, game_player_dll], []
            )
            self.assertEqual(rc_11, 0, f"AD11 REGRESSION: PackageCache types failed Release Player compile:\n{out_11}")

    def test_21_build_guard_allows_non_upm_but_blocks_corrupt_settings_and_broken_upm(self):
        if os.name != "nt":
            self.skipTest("Roslyn .NET 6 compile harness runs on Windows")
        ed = csc_matrix.find_unity_editor_data()
        if ed is None or not (ed / "NetCoreRuntime/dotnet.exe").is_file():
            self.skipTest("Unity Editor .NET 6 runtime not found")
        dotnet = ed / "NetCoreRuntime/dotnet.exe"
        refs = _net6_refs(ed)

        with scratch() as td:
            work = Path(td)
            shim_cs = work / "Guard21Shim.cs"
            shim_cs.write_text(BUILD_GUARD_21_SHIM_CS, encoding="utf8")
            drv_cs = work / "Guard21Driver.cs"
            drv_cs.write_text(BUILD_GUARD_21_DRIVER_CS, encoding="utf8")
            rc, out, exe = csc_matrix._run_csc(
                ed,
                work,
                "Guard21Driver",
                [shim_cs, ROOT / "upm/Editor/XZLuaSettings.cs", ROOT / "upm/Editor/XZLuaEngineSwitcher.cs", drv_cs],
                refs,
                ["UNITY_EDITOR", "UNITY_2022_3_OR_NEWER"],
                target="exe",
            )
            self.assertEqual(rc, 0, f"Guard21Driver compile failed:\n{out}")
            _write_runtimeconfig(work / "Guard21Driver.runtimeconfig.json")

            proc = subprocess.run(
                [str(dotnet), str(exe), str(work / "proj")],
                cwd=work,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf8",
            )
            self.assertEqual(proc.returncode, 0, f"Guard21Driver failed:\n{proc.stdout}")
            self.assertIn("GUARD21_ALL_PASSED", proc.stdout)

    def test_22_and_25_win64_msvc_flags_constexpr_mutex_and_ltcg(self):
        native_py = (ROOT / "tools/native.py").read_text("utf8")
        fault_py = (ROOT / "tools/native_fault_test.py").read_text("utf8")
        self.assertIn("/D_DISABLE_CONSTEXPR_MUTEX_CONSTRUCTOR", native_py)
        self.assertIn("/D_DISABLE_CONSTEXPR_MUTEX_CONSTRUCTOR", fault_py)
        self.assertIn("'/O2', '/Ob2', '/Ot', '/GL'", native_py)
        self.assertIn("'/LTCG'", native_py)
        if os.name == "nt":
            dlls = funplus_upm.resolve_win64_dlls()
            aot_dir = dlls["aot"].parent
            rsp = aot_dir / "compile.rsp"
            link_rsp = aot_dir / "link.rsp"
            if rsp.is_file():
                rsp_txt = rsp.read_text("utf-8-sig")
                self.assertIn("/D_DISABLE_CONSTEXPR_MUTEX_CONSTRUCTOR", rsp_txt)
                self.assertIn("/Ob2", rsp_txt)
                self.assertIn("/GL", rsp_txt)
                self.assertIn("/LTCG", link_rsp.read_text("utf-8-sig"))

    def test_27_xzluac_roundtrip_and_strip_locvars_across_three_engines(self):
        if os.name != "nt":
            self.skipTest("Win64 3-engine ctypes roundtrip runs on Windows")
        dlls = funplus_upm.resolve_win64_dlls()
        sample_lua = (
            "\ufeff"  # UTF-8 BOM must be accepted cleanly
            "local upSecret = 100\n"
            "local function innerHelper(alphaParam, betaParam)\n"
            "  local secretLocalVarName = alphaParam + betaParam + upSecret\n"
            "  local locName, _ = debug.getlocal(1, 3)\n"
            "  return secretLocalVarName, locName\n"
            "end\n"
            "local function boomAtLine11()\n"
            "  local pad1 = 1\n"
            "  local pad2 = 2\n"
            "  local pad3 = pad1 + pad2\n"
            "  error('DELIBERATE_BOOM_' .. pad3)\n"
            "end\n"
            "local sum, locName = innerHelper(20, 3)\n"
            "local ok, err = pcall(boomAtLine11)\n"
            "return sum, locName, ok, err\n"
        )
        # Line 11 is `error('DELIBERATE_BOOM_' .. pad3)`
        full_bc = xzluac.compile_source(sample_lua, chunk_name="@game/test27.lua", plugin=dlls["aot"])
        stripped_loc_bc = xzluac.compile_source(
            sample_lua, chunk_name="@game/test27.lua", strip_locvars=True, plugin=dlls["aot"]
        )
        stripped_all_bc = xzluac.compile_source(
            sample_lua, chunk_name="@game/test27.lua", strip_all=True, plugin=dlls["aot"]
        )
        self.assertLess(len(stripped_loc_bc), len(full_bc), "--strip-locvars should shrink bytecode")
        self.assertLess(len(stripped_all_bc), len(stripped_loc_bc), "--strip-all should shrink further")
        self.assertNotIn(b"secretLocalVarName", stripped_loc_bc)
        self.assertIn(b"secretLocalVarName", full_bc)

        # Execute ALL 3 bytecode variants across ALL 3 engines (D+ bridge, E1 aot, E2 jit)!
        def run_chunk(dll_path: Path, bc: bytes):
            lib = ctypes.CDLL(str(dll_path))
            lib.luaL_newstate.restype = ctypes.c_void_p
            lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
            lib.lua_close.argtypes = [ctypes.c_void_p]
            lib.luaL_loadbufferx.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_char_p]
            lib.luaL_loadbufferx.restype = ctypes.c_int
            lib.lua_pcallk.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ssize_t, ctypes.c_void_p]
            lib.lua_pcallk.restype = ctypes.c_int
            lib.lua_tointegerx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            lib.lua_tointegerx.restype = ctypes.c_longlong
            lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            lib.lua_tolstring.restype = ctypes.c_char_p
            lib.lua_toboolean.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.lua_toboolean.restype = ctypes.c_int
            L = lib.luaL_newstate()
            self.assertTrue(L)
            try:
                lib.luaL_openlibs(L)
                rc = lib.luaL_loadbufferx(L, bc, len(bc), b"@game/test27.lua", b"b")
                self.assertEqual(rc, 0, f"{dll_path.parent.name}: loadbufferx failed")
                self.assertEqual(lib.lua_pcallk(L, 0, 4, 0, 0, None), 0)
                val = lib.lua_tointegerx(L, 1, None)
                loc = (lib.lua_tolstring(L, 2, None) or b"").decode("utf8")
                ok = bool(lib.lua_toboolean(L, 3))
                err = (lib.lua_tolstring(L, 4, None) or b"").decode("utf8")
                return val, loc, ok, err
            finally:
                lib.lua_close(L)

        for tag in ("bridge", "aot", "jit"):
            v0, l0, ok0, e0 = run_chunk(dlls[tag], full_bc)
            self.assertEqual(v0, 123)
            self.assertEqual(l0, "secretLocalVarName")
            self.assertFalse(ok0)
            self.assertIn("game/test27.lua:11:", e0)

            v1, l1, ok1, e1 = run_chunk(dlls[tag], stripped_loc_bc)
            self.assertEqual(v1, 123)
            self.assertEqual(l1, "(*temporary)", f"{tag}: --strip-locvars did not strip local var name (got {l1!r})")
            self.assertFalse(ok1)
            self.assertIn("game/test27.lua:11:", e1, f"{tag}: --strip-locvars lost source/lineinfo: {e1!r}")

            v2, l2, ok2, e2 = run_chunk(dlls[tag], stripped_all_bc)
            self.assertEqual(v2, 123)
            self.assertEqual(l2, "(*temporary)")
            self.assertFalse(ok2)
            self.assertIn("DELIBERATE_BOOM_3", e2)
            self.assertNotIn("test27.lua:11:", e2)

        # Also verify CLI batch --src-dir / --dst-dir mode
        with scratch() as td:
            work = Path(td)
            sdir = work / "src"
            ddir = work / "out"
            (sdir / "sub").mkdir(parents=True)
            (sdir / "sub/a.lua").write_text("return 40 + 2\n", encoding="utf8")
            rc = xzluac.main(
                ["--src-dir", str(sdir), "--dst-dir", str(ddir), "--strip-locvars", "--plugin", str(dlls["aot"])]
            )
            self.assertEqual(rc, 0)
            out_luac = ddir / "sub/a.luac"
            self.assertTrue(out_luac.is_file())
            self.assertTrue(out_luac.read_bytes().startswith(b"\x1bLua"))

            # AD03: Single-file and batch modes MUST refuse to overwrite input source files (exact bytes preserved!)
            orig_bytes = b"return 42\n"
            single_src = work / "keep_me.lua"
            single_src.write_bytes(orig_bytes)
            rc_ov1 = xzluac.main([str(single_src), "-o", str(single_src), "--plugin", str(dlls["aot"])])
            self.assertNotEqual(rc_ov1, 0, "AD03: single-file overwrite must fail")
            self.assertEqual(single_src.read_bytes(), orig_bytes, "AD03: single-file input was corrupted!")

            bdir = work / "batch_ov"
            bdir.mkdir(parents=True)
            bsrc = bdir / "s.lua"
            bsrc.write_bytes(orig_bytes)
            rc_ov2 = xzluac.main(
                ["--src-dir", str(bdir), "--dst-dir", str(bdir), "--out-ext", ".lua", "--plugin", str(dlls["aot"])]
            )
            self.assertNotEqual(rc_ov2, 0, "AD03: batch same-dir overwrite must fail")
            self.assertEqual(bsrc.read_bytes(), orig_bytes, "AD03: batch input was corrupted!")

            # AD13: Non-existent --src-dir MUST fail with non-zero exit; existing empty dir succeeds with 0
            rc_missing = xzluac.main(
                ["--src-dir", str(work / "does_not_exist"), "--dst-dir", str(ddir), "--plugin", str(dlls["aot"])]
            )
            self.assertNotEqual(rc_missing, 0, "AD13: missing --src-dir must return non-zero")
            empty_dir = work / "empty_src"
            empty_dir.mkdir(parents=True)
            rc_empty = xzluac.main(
                ["--src-dir", str(empty_dir), "--dst-dir", str(ddir), "--plugin", str(dlls["aot"])]
            )
            self.assertEqual(rc_empty, 0, "AD13: existing empty --src-dir should exit 0")

            # AD12: find_default_plugin locates formal Linux & macOS package paths
            import unittest.mock as mock
            with mock.patch("platform.system", return_value="Linux"):
                lp = xzluac.find_default_plugin()
                self.assertTrue(lp.as_posix().endswith("Linux/x86_64/libxlua.so"), f"AD12 Linux path mismatch: {lp}")
            with mock.patch("platform.system", return_value="Darwin"):
                mp = xzluac.find_default_plugin()
                self.assertTrue(mp.as_posix().endswith("macOS/xlua.bundle/Contents/MacOS/xlua"), f"AD12 macOS path mismatch: {mp}")

            # AD16: Shebang first line (#!...) compiles cleanly and preserves exact line 2+ line numbers!
            shebang_ok = b"\xef\xbb\xbf#!/usr/bin/env lua\nreturn 42, 'ok', true, ''\n"
            shebang_err = b"#!/usr/bin/env lua\nlocal ok, e = pcall(function() error('AD16_LINE2') end); return 7, 'x', ok, e\n"
            bc_sh_ok = xzluac.compile_source(shebang_ok, chunk_name="@sh_ok.lua", plugin=dlls["aot"])
            bc_sh_err = xzluac.compile_source(shebang_err, chunk_name="@sh_err.lua", strip_locvars=True, plugin=dlls["aot"])
            for tag in ("bridge", "aot", "jit"):
                sv, _, sok, _ = run_chunk(dlls[tag], bc_sh_ok)
                self.assertEqual((sv, sok), (42, True), f"AD16 {tag} shebang return mismatch")
                ev, _, eok, emsg = run_chunk(dlls[tag], bc_sh_err)
                self.assertEqual((ev, eok), (7, False), f"AD16 {tag} shebang error return mismatch")
                self.assertIn("sh_err.lua:2:", emsg, f"AD16 {tag} shebang shifted line 2 number: {emsg!r}")

    def test_30b_compat51_openresty_table_extensions_and_preload(self):
        if os.name != "nt":
            self.skipTest("Win64 compat51 build test runs on Windows")
        with scratch() as td:
            out = Path(td) / "aot_compat51"
            out.mkdir(parents=True)
            dll = native.compile_vm(out, jit=False, standard=False, compat51=True)
            script = r"""
                assert(type(table.new) == 'function')
                assert(type(table.clear) == 'function')
                assert(type(table.isempty) == 'function')
                assert(type(table.isarray) == 'function')
                assert(type(table.nkeys) == 'function')
                assert(type(table.clone) == 'function')

                -- OpenResty require('table.*') preload entries
                assert(require('table.new') == table.new)
                assert(require('table.clear') == table.clear)
                assert(require('table.isempty') == table.isempty)
                assert(require('table.isarray') == table.isarray)
                assert(require('table.nkeys') == table.nkeys)
                assert(require('table.clone') == table.clone)

                -- table.isempty
                assert(table.isempty({}) == true)
                assert(table.isempty({ 1 }) == false)
                assert(table.isempty({ a = 1 }) == false)
                local t = { 1, a = 2 }
                table.clear(t)
                assert(table.isempty(t) == true)

                -- table.nkeys
                assert(table.nkeys({}) == 0)
                assert(table.nkeys({ 10, 20, 30 }) == 3)
                assert(table.nkeys({ 10, 20, a = 1, b = 2 }) == 4)

                -- table.isarray (exact OpenResty LuaJIT-2.1 semantics)
                assert(table.isarray({}) == true)
                assert(table.isarray({ 10, 20, 30 }) == true)
                assert(table.isarray({ [1] = 'a', [3] = 'c' }) == true)
                assert(table.isarray({ [0] = 'zero' }) == false)
                assert(table.isarray({ [-1] = 'neg' }) == false)
                assert(table.isarray({ [1.5] = 'frac' }) == false)
                assert(table.isarray({ ['1'] = 'str_one' }) == false)
                assert(table.isarray({ 1, a = 2 }) == false)

                -- table.clone (shallow copy, does NOT copy metatable)
                local mt = { __index = { extra = 99 } }
                local sub = { v = 7 }
                local src = setmetatable({ 10, 20, s = sub, k = 'hi' }, mt)
                local cp = table.clone(src)
                assert(cp ~= src and cp[1] == 10 and cp[2] == 20 and cp.s == sub and cp.k == 'hi')
                assert(getmetatable(cp) == nil and cp.extra == nil)
                cp[1] = 999
                assert(src[1] == 10)

                -- AD14: table.clone on sparse power-of-2 table must NOT allocate a 65,536-slot array (~1 MiB)
                local sparse = table.new(0, 32)
                for i = 0, 16 do sparse[2 ^ i] = i + 1 end
                collectgarbage('collect'); collectgarbage('collect')
                collectgarbage('stop')
                local kb0 = collectgarbage('count')
                local spCopy = table.clone(sparse)
                local kb1 = collectgarbage('count')
                collectgarbage('restart')
                assert(kb1 - kb0 < 64, 'AD14 sparse table.clone over-allocated ' .. tostring(kb1 - kb0) .. ' KiB!')
                assert(table.nkeys(spCopy) == 17)
                for i = 0, 16 do
                    assert(spCopy[2 ^ i] == i + 1, 'AD14 missing sparse key 2^' .. i)
                end
            """
            # Run in child process so DLL handle is released before scratch cleanup!
            runner = (
                "import ctypes, sys\n"
                "lib = ctypes.CDLL(sys.argv[1])\n"
                "lib.luaL_newstate.restype = ctypes.c_void_p\n"
                "lib.luaL_openlibs.argtypes = [ctypes.c_void_p]\n"
                "lib.lua_close.argtypes = [ctypes.c_void_p]\n"
                "lib.luaL_loadstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p]\n"
                "lib.luaL_loadstring.restype = ctypes.c_int\n"
                "lib.lua_pcallk.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ssize_t, ctypes.c_void_p]\n"
                "lib.lua_pcallk.restype = ctypes.c_int\n"
                "lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]\n"
                "lib.lua_tolstring.restype = ctypes.c_char_p\n"
                "L = lib.luaL_newstate()\n"
                "lib.luaL_openlibs(L)\n"
                "code = sys.stdin.buffer.read()\n"
                "rc = lib.luaL_loadstring(L, code)\n"
                "assert rc == 0, lib.lua_tolstring(L, -1, None)\n"
                "rc = lib.lua_pcallk(L, 0, 0, 0, 0, None)\n"
                "assert rc == 0, lib.lua_tolstring(L, -1, None)\n"
                "lib.lua_close(L)\n"
                "print('COMPAT51_OPENRESTY_OK')\n"
            )
            proc = subprocess.run(
                [sys.executable, "-B", "-c", runner, str(dll)],
                input=script.encode("utf8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            self.assertEqual(proc.returncode, 0, f"compat51 OpenResty test failed:\n{proc.stdout.decode('utf8', 'replace')}")
            self.assertIn(b"COMPAT51_OPENRESTY_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
