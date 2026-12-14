#if XZ_CURRENT
using System;
using System.Collections.Generic;
using Bench;
using XLua;

public static class XLuaBenchConfig
{
    [CSharpCallLua]
    public static List<Type> CSharpCallLua = new List<Type>
    {
        typeof(IBenchLuaProxy),
    };
}
#else
using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using Bench;
using UnityEngine;
using XLua;

public static class XLuaBenchConfig
{
    [LuaCallCSharp]
    public static List<Type> LuaCallCSharp = new List<Type>
    {
        typeof(BenchTarget),
        typeof(Vec3),
        typeof(Unit),
        typeof(Vector3),
        typeof(Transform),
        typeof(List<int>),
        typeof(List<Vector3>),
        typeof(Dictionary<string, int>),
    };

    [GCOptimize]
    public static List<Type> GCOptimize = new List<Type>
    {
        typeof(Vec3),
    };

    [CSharpCallLua]
    public static List<Type> CSharpCallLua = new List<Type>
    {
        typeof(Action<int>),
        typeof(Func<string>),
        typeof(Func<int, int, int>),
        typeof(Func<Vector3, Vector3>),
        typeof(Func<Vec3, Vec3>),
        typeof(Func<string, int>),
        typeof(IBenchLuaProxy),
    };

    [BlackList]
    public static Func<MemberInfo, bool> ByRefLikeFilter = memberInfo =>
    {
        switch (memberInfo)
        {
            case MethodInfo mi:
                return mi.ReturnType.IsByRefLike || mi.GetParameters().Any(p => p.ParameterType.IsByRefLike);
            case PropertyInfo pi:
                return pi.PropertyType.IsByRefLike;
            case ConstructorInfo ci:
                return ci.GetParameters().Any(p => p.ParameterType.IsByRefLike);
            default:
                return false;
        }
    };
}
#endif
