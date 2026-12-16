#if UNITY_EDITOR
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

// Only staged in a disposable batchmode project alongside UpstreamTests.
public static class AutoPlay
{
    const string Repeat = "XZLua.Tests.RepeatPlay";

    public static void Enter()
    {
        EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        EditorApplication.EnterPlaymode();
    }

    [InitializeOnLoadMethod]
    static void Install()
    {
        EditorApplication.playModeStateChanged += state =>
        {
            if (state == PlayModeStateChange.EnteredEditMode && SessionState.GetInt(Repeat, 0) == 1)
            {
                SessionState.SetInt(Repeat, 2);
                EditorApplication.delayCall += EditorApplication.EnterPlaymode;
            }
        };
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
    static void Watch()
    {
        var marker = XLua.SignatureCalls.ActiveId;
        Debug.Log($"XZPLAY|{Application.isPlaying}|{XLua.DelegateBridge.Gen_Flag}|{marker}");
        Application.logMessageReceived += Result;
    }

    static void Result(string line, string trace, LogType kind)
    {
        if (!line.StartsWith("XZRESULT|")) return;
        Application.logMessageReceived -= Result;
        if (line != "XZRESULT|3|273|0|suspended")
            EditorApplication.delayCall += () => EditorApplication.Exit(1);
        else if (SessionState.GetInt(Repeat, 0) == 0)
        {
            SessionState.SetInt(Repeat, 1);
            EditorApplication.delayCall += EditorApplication.ExitPlaymode;
        }
        else
            EditorApplication.delayCall += () => EditorApplication.Exit(0);
    }
}
#endif
