using System;
using System.Collections.Generic;
using UnityEngine;
using XLua;

[LuaCallCSharp]
public sealed class NoNamespace { public int Value; }

namespace Check.One
{
    [LuaCallCSharp]
    public sealed class Entry
    {
        public int Value;
        public int Read() => Value;
        public class Nested { public int Value; }
    }
}

namespace Check.Two
{
    // The translator's compatibility path is xLua reflection. Leave this
    // type out of xLua codegen and preserve the members explicitly below.
#if XZ_UPSTREAM_REFLECTION
    [UnityEngine.Scripting.Preserve]
#else
    [LuaCallCSharp]
#endif
    public sealed class Entry
    {
        [UnityEngine.Scripting.Preserve] public readonly int Value = 19;
        [UnityEngine.Scripting.Preserve] public int Read() => Value;
    }
}

namespace Check
{
    internal abstract class RegistrationProbe
#if !XZ_UPSTREAM_REFLECTION
        : SignatureCalls
#endif
    {
        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        public static void Run()
        {
            try
            {
                var types = new[] {
                    typeof(NoNamespace), typeof(One.Entry), typeof(Two.Entry), typeof(One.Entry.Nested),
                    typeof(int), typeof(int[]), typeof(int[,]), typeof(List<int>),
                    typeof(Dictionary<,>), typeof(Dictionary<int,List<string>>),
                    typeof(Dictionary<,>).GetGenericArguments()[0], typeof(int).MakeByRefType()
                };
#if !XZ_UPSTREAM_REFLECTION
                foreach (Type t in types)
                    if (!string.Equals(TypeKey(t), t.FullName, StringComparison.Ordinal))
                        throw new Exception("type name mismatch for " + t);
#endif
                int observed;
                using (var first = new LuaEnv())
                {
                    const string init = @"
                        local T=CS.Check.One.Entry
                        local U=CS.Check.Two.Entry
                        assert(T ~= U and T == CS.Check.One.Entry)
                        a=T() a.Value=7
                        b=U()
                        assert(a:Read()==7 and b:Read()==19)
                        local ok=pcall(function() b.Value=20 end)
                        assert(b.Value==(ok and 20 or 19) and b:Read()==b.Value)
                        observed=b.Value
                        local c=CS.NoNamespace() c.Value=23 assert(c.Value==23)
                        local d=T.Nested() d.Value=17 assert(d.Value==17)
                    ";
                    first.DoString(init);
                    observed = first.Global.Get<int>("observed");
                    using (var second = new LuaEnv())
                    {
                        second.DoString(init);
                        second.DoString("a.Value=44 assert(a:Read()==44)");
                        if (second.Global.Get<int>("observed") != observed)
                            throw new Exception("different registry observations");
                    }
                    first.FullGc();
                    first.Tick();
                    first.DoString("assert(a:Read()==7 and b:Read()==observed)");
                }
                Debug.Log("XZRESULT|registration-ok|" + types.Length + "|" + observed);
            }
            catch (Exception ex) { Debug.LogError("XZFAIL|" + ex); }
#if !UNITY_EDITOR
            Application.Quit();
#endif
        }
    }
}
