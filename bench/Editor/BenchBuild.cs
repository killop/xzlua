using System;
using UnityEditor;

public static class BenchBuild
{
    public static void Generate()
    {
#if XZ_CURRENT
        if (ZLua.CppCodeGen.XLuaInterfaceProxyCodegen.Generate() < 1)
            throw new InvalidOperationException("Missing benchmark proxy");
        AssetDatabase.Refresh();
#endif
        ControlBuild.Generate();
    }
}
