using System;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using CSObjectWrapEditor;
using UnityEditor;
using UnityEditor.Build;
using UnityEngine;
using XLua;

// Executed only in a new test project, before any generated assembly is loaded.
public static class BindingOwnership
{
    static void Check(bool ok,string name)
    {
        if (!ok) throw new Exception(name);
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static void Retain(LuaEnv env)
    {
        Action held=env.LoadString<Action>("ran=true");
        bool refused=false;
        try { env.Dispose(); }
        catch (InvalidOperationException e) { refused=e.Message.Contains("C# callback"); }
        Check(refused,"accepted a live external callback");
        held();
        Check(env.Global.Get<bool>("ran"),"failed disposal invalidated callback");
        GC.KeepAlive(held);
    }

    public static void Run()
    {
        var env=new LuaEnv();
        Retain(env);
        GC.Collect();
        GC.WaitForPendingFinalizers();
        env.Tick();
        env.Dispose();

        string prior=GeneratorConfig.common_path;
        var cls=typeof(GeneratorConfig).Assembly.GetType("CSObjectWrapEditor.BindingGeneration",true);
        var generate=cls.GetMethod("Synchronize",BindingFlags.NonPublic|BindingFlags.Static);
        string Generate(string path)
        {
            GeneratorConfig.common_path=path+"/";
            return (string)generate.Invoke(null,new object[] {false});
        }
        try
        {
            const string a="Assets/TestOld", b="Assets/TestNew", file="/XZSignatures.g.cs";
            string first=Generate(a);
            File.WriteAllText(a+"/Keep.cs","// project file\n");
            AssetDatabase.Refresh();
            Check(File.Exists(a+file),"missing old output");
            string original=File.ReadAllText(a+file);
            File.AppendAllText(a+file,"// project edit\n");
            bool blocked=false;
            try { Generate(b); }
            catch (TargetInvocationException e) when (e.InnerException is BuildFailedException)
            {
                blocked=e.InnerException.Message.Contains("XZSignatures");
            }
            Check(blocked && !File.Exists(b+file) && File.ReadAllText(a+file).EndsWith("// project edit\n"),
                  "changed an edited binding");
            File.WriteAllText(a+file,original);
            Check(Generate(b)==first && !File.Exists(a+file) && File.Exists(b+file),"move GenPath");
            Check(File.Exists(a+"/Keep.cs"),"removed handwritten script");
            AssetDatabase.Refresh();
            File.WriteAllText(b+"/Keep.cs","// project file\n");
            cls.GetMethod("ClearOwned",BindingFlags.NonPublic|BindingFlags.Static).Invoke(null,null);
            Check(!File.Exists(b+file) && File.Exists(b+"/Keep.cs"),"clear ownership");
            Debug.Log("XZOWNED|ok");
        }
        finally { GeneratorConfig.common_path=prior; }
    }
}
