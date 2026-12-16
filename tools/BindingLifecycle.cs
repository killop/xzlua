using System;
using System.IO;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

// Disposable Editor fixture. An old signature referring to the removed
// field must not keep the user assembly from compiling indefinitely.
public static class BindingLifecycle
{
    const string Stage = "XZLua.Tests.Rename";
    static string Signature => Path.Combine(CSObjectWrapEditor.GeneratorConfig.common_path, "XZSignatures.g.cs");
    const string Source = "Assets/BoundCounter.cs";

    public static void Enter()
    {
        EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        EditorSettings.enterPlayModeOptions = EnterPlayModeOptions.DisableDomainReload;
        EditorSettings.enterPlayModeOptionsEnabled = true;
        SessionState.SetInt(Stage, 1);
        EditorApplication.EnterPlaymode();
    }

    [InitializeOnLoadMethod]
    static void Install()
    {
        EditorApplication.playModeStateChanged += state =>
        {
            int phase = SessionState.GetInt(Stage, 0);
            if (phase == 0) return;
            if (state == PlayModeStateChange.EnteredPlayMode)
            {
                string code = File.ReadAllText(Signature);
                bool success = XLua.DelegateBridge.Gen_Flag &&
                    (phase == 1 ? code.Contains(".@Before") :
                     phase == 3 && code.Contains(".@After") && !code.Contains(".@Before"));
                Debug.Log($"XZRENAME|{phase}|{success}");
                if (!success || phase == 3)
                    EditorApplication.delayCall += () => EditorApplication.Exit(success ? 0 : 1);
                else
                    EditorApplication.delayCall += EditorApplication.ExitPlaymode;
            }
            if (state == PlayModeStateChange.EnteredEditMode && phase == 1 &&
                XLua.DelegateBridge.Gen_Flag)
            {
                SessionState.SetInt(Stage, 2);
                EditorApplication.delayCall += () =>
                {
                    File.WriteAllText(Source, File.ReadAllText(Source).Replace("Before", "After"));
                    AssetDatabase.Refresh();
                };
            }
        };
        if (SessionState.GetInt(Stage, 0) == 2)
        {
            SessionState.SetInt(Stage, 3);
            EditorApplication.delayCall += EditorApplication.EnterPlaymode;
        }
    }
}
