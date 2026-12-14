using System;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class ControlBuild
{
    const string Scene = "Assets/Control.unity";

    public static void Install()
    {
        PlayerSettings.SetScriptingBackend(BuildTargetGroup.Standalone, ScriptingImplementation.IL2CPP);
        PlayerSettings.SetIl2CppCompilerConfiguration(BuildTargetGroup.Standalone, Il2CppCompilerConfiguration.Release);
        PlayerSettings.SetManagedStrippingLevel(BuildTargetGroup.Standalone, ManagedStrippingLevel.Minimal);
        EditorUserBuildSettings.development = false;
        UnityEditor.WindowsStandalone.UserBuildSettings.createSolution = false;
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        if (!EditorSceneManager.SaveScene(scene, Scene)) throw new Exception("Scene creation failed");
        EditorBuildSettings.scenes = new[] { new EditorBuildSettingsScene(Scene, true) };
#if XZ_CURRENT
        var config = ZLua.Settings.Instance;
        config.enable = true;
        config.luaVersionId = Environment.GetEnvironmentVariable("ZLUA_LUA_VERSION_ID");
        config.enableNativeJit = Environment.GetEnvironmentVariable("XZ_PROFILE") == "C2";
        config.enableInlineMathStructs = true;
        config.enableDebugger = false;
        ZLua.Settings.Save();
        new ZLua.LocalInstaller().InstallLocal();
#endif
        AssetDatabase.SaveAssets();
        Debug.Log("XZINSTALL|" + Application.unityVersion);
    }

    public static void Generate()
    {
#if XZ_CURRENT
        ZLua.Menus.GenerateAll();
#else
        CSObjectWrapEditor.Generator.GenAll();
#endif
        AssetDatabase.Refresh();
        Debug.Log("XZGENERATE|done");
    }

    public static void Build()
    {
        var output = Environment.GetEnvironmentVariable("XZ_OUTPUT");
        var result = BuildPipeline.BuildPlayer(new[] { Scene }, output, BuildTarget.StandaloneWindows64, BuildOptions.None);
        if (result.summary.result != BuildResult.Succeeded || result.summary.totalErrors != 0)
            throw new Exception("Win64 build failed");
        Debug.Log("XZBUILD|" + result.summary.totalSize + "|" +
            PlayerSettings.GetScriptingBackend(BuildTargetGroup.Standalone) + "|" +
            PlayerSettings.GetIl2CppCompilerConfiguration(BuildTargetGroup.Standalone) + "|" +
            PlayerSettings.GetManagedStrippingLevel(BuildTargetGroup.Standalone));
    }
}
