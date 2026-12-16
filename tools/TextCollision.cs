#if UNITY_EDITOR && !XZLUA_FRESH_STRINGS
using System;
using System.Reflection;
using System.Collections.Generic;
using Unity.Profiling;
using UnityEngine;
using XLua;
using Lua = XLua.LuaDLL.Lua;

// Keep every candidate alive, then alternate four interned keys that
// share the high eight hash bits. Pointer addresses vary between runs.
public static class TextCollision
{
    public static void Run()
    {
        using (var env = new LuaEnv())
        {
            const BindingFlags flags = BindingFlags.NonPublic | BindingFlags.Instance;
            var L = (IntPtr)typeof(LuaEnv).GetField("rawL",flags).GetValue(env);
            var owner = (ObjectTranslator)typeof(LuaEnv).GetField("translator",flags).GetValue(env);
            int top = Lua.lua_gettop(L);
            var reader = typeof(ObjectTranslator).GetMethod("Reader",flags).MakeGenericMethod(typeof(string));
            var read = (Func<IntPtr,int,string>)reader.Invoke(owner,new object[]{false});
            var roots = new List<int>();
            var groups = new List<int>[256];
            var keys = new List<string>();
            try
            {
                for (int i = 0; i <= 3 * groups.Length; ++i)
                {
                    string key = "key" + i;
                    keys.Add(key);
                    Lua.lua_pushstring(L, key);
                    var p = Lua.lua_tolstring(L, -1, out _);
                    roots.Add(Lua.luaL_ref(L));
                    uint bucket = unchecked((uint)(p.ToInt64() >> 3) * 2654435761u) >> 24;
                    var group = groups[bucket] ?? (groups[bucket] = new List<int>());
                    group.Add(i);
                    if (group.Count != 4) continue;
                    foreach (int k in group) Lua.lua_getref(L, roots[k]);
                    for (int n=0; n<3; ++n)
                    {
                        using var rec = ProfilerRecorder.StartNew(ProfilerCategory.Memory, "GC.Alloc", 4096,
                            ProfilerRecorderOptions.CollectOnlyOnCurrentThread);
                        for (int j=0; j<1000; ++j)
                        {
                            int index = j & 3;
                            if (read(L, top+index+1) != keys[group[index]])
                                throw new Exception("wrong text in colliding slot");
                        }
                        int count = rec.Valid ? rec.Count : -1;
                        Debug.Log($"XZCOLLIDE|{n}|{count}");
                        if (n > 0 && count != 0) throw new Exception("unexpected allocation for cached text");
                    }
                    return;
                }
                throw new Exception("collision fixture failed");
            }
            finally
            {
                Lua.lua_settop(L, top);
                foreach (int id in roots) Lua.luaL_unref(L, Lua.xlua_get_registry_index(), id);
            }
        }
    }
}
#endif
