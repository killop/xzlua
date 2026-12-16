using System;
using System.IO;
using UnityEngine;

// Invoke the same suite entry point as Tencent's Main.Start, without a UI.
public static class UpstreamTests
{
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    public static void Run()
    {
        Application.SetStackTraceLogType(LogType.Log, StackTraceLogType.None);
        Directory.CreateDirectory(LuaTestCommon.resultPath);
        try
        {
            var run = LuaEnvSingleton.Instance.DoString(
                "require 'main'; local s=GetRunStatInfo(); " +
                "return s.iTotalSuite,s.iTotalCase,s.iFailedNum,coroutine.status(co)");
            Debug.Log("XZRESULT|" + string.Join("|", run));
        }
        catch (Exception e)
        {
            Debug.Log("XZRESULT|ERROR|" + e);
        }
#if !UNITY_EDITOR
        Application.Quit();
#endif
    }
}
