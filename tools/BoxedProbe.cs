#if XZLUA_BOXED_VECTORS && !UNITY_EDITOR
using UnityEngine;
using XLua;

internal static class BoxedProbe
{
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterAssembliesLoaded)]
    static void Check()
    {
        using (var env = new LuaEnv())
        {
            env.DoString("local a=CS.UnityEngine.Vector3(1,2,3); local b=a; b.x=9; assert(a.x==9 and b.x==9)");
        }
        Debug.Log("XZBOXED|alias");
    }
}
#endif
