using System;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Threading;

namespace XLua
{
    // Only CLR declaration facts belong here. The owner, receiver offset, checkers,
    // converters, delegate, strictness and invocation frames belong to a LuaEnv.
    internal sealed class MethodDescription
    {
        // Bounded per scripting domain. Exact MethodBase identity is conservative
        // for reflected types and closed generics. A collision only costs analysis.
        // Assembly reload creates a new domain. Never retain dynamic/custom methods.
        const int Capacity = 1024;
        static readonly MethodDescription[] recent = new MethodDescription[Capacity];
        internal static void Reset() => Array.Clear(recent, 0, recent.Length);
        readonly MethodBase member;
        internal readonly Type[] Parameters, Inputs;
        internal readonly int[] In, Out, Ref;
        internal readonly bool[] Packed, Optional;
        internal readonly object[] Defaults;
        internal readonly Type Rest;
        internal readonly bool Void, Unary;
        readonly bool cacheable = true;

        internal static MethodDescription Describe(MethodBase method)
        {
            if (method.GetType().Assembly != typeof(MethodBase).Assembly ||
                method.DeclaringType == null || method.DeclaringType.Assembly.IsDynamic)
                return new MethodDescription(method);
            int index = RuntimeHelpers.GetHashCode(method) & (Capacity-1);
            var old = Volatile.Read(ref recent[index]);
            if (old != null && ReferenceEquals(old.member,method))
            {
                XZDiagnostics.MetadataHit();
                return old;
            }
            // A failed analysis must leave the previous entry intact. Concurrent
            // misses can build equivalent immutable descriptions independently.
            var result = new MethodDescription(method);
            if (result.cacheable)
            {
                var replaced = Interlocked.Exchange(ref recent[index],result);
                XZDiagnostics.PublishedDescription(replaced != null);
            }
            return result;
        }

        // Plain input slots have the same ordering for every declaration.
        // Share the immutable mapping for common arities, never the member,
        // by-ref positions, defaults or a translator-bound checker.
        static readonly int[][] identity = {
            Array.Empty<int>(), new[] { 0 }, new[] { 0,1 }, new[] { 0,1,2 }, new[] { 0,1,2,3 }
        };

        static T[] Slots<T>(int size) => size == 0 ? Array.Empty<T>() : new T[size];

        // Same default-value rules as xLua. Values outside the normal constant
        // types are deliberately local to the binding that requested them.
        static object Default(ParameterInfo parameter)
        {
            var value = parameter.DefaultValue;
            var type = parameter.ParameterType;
            if (type.IsByRef) type = type.GetElementType();
            if (value == null || type.IsInstanceOfType(value)) return value;
            if (value is Missing) return type.IsValueType ? Activator.CreateInstance(type) : (type == typeof(object) ? (object)Missing.Value : null);
            var target = Nullable.GetUnderlyingType(type) ?? type;
            if (target.IsEnum) return Enum.ToObject(target, value);
            if (target.IsInterface || target == typeof(object)) return value;
            return Convert.ChangeType(value, target);
        }

        internal static bool IsPureOut(ParameterInfo p) =>
            p.ParameterType.IsByRef && !p.IsIn && p.IsOut;

        internal static bool IsReadOnlyIn(ParameterInfo p) =>
            p.ParameterType.IsByRef && p.IsIn && !p.IsOut;

        internal static bool IsOutputByRef(ParameterInfo p) =>
            p.ParameterType.IsByRef && !(p.IsIn && !p.IsOut);

        MethodDescription(MethodBase method)
        {
            member = method;
            var args = method.GetParameters();
            int input = 0, output = 0;
            bool optional = false;
            bool anyByRef = false;
            foreach (var p in args)
            {
                if (p.ParameterType.IsByRef) anyByRef = true;
                bool pureOut = IsPureOut(p);
                if (!pureOut)
                {
                    ++input;
                    optional |= p.IsOptional;
                }
                if (IsOutputByRef(p)) ++output;
            }
            Parameters = Slots<Type>(args.Length);
            bool plain = output == 0;
            bool sharedOrder = plain && input < identity.Length;
            In = sharedOrder ? identity[input] : Slots<int>(input);
            Out = Slots<int>(output);
            Ref = Slots<int>(output == 0 ? 0 : args.Length);

            Packed = Slots<bool>(input);
            if (optional)
            {
                Optional = Slots<bool>(input);
                Defaults = Slots<object>(input);
            }
            if (args.Length != 0 && ZLua.Emit.ParamsArrayUtil.IsParamsParameter(args[args.Length-1]))
                Rest = args[args.Length-1].ParameterType.GetElementType();
            Inputs = plain && !anyByRef && Rest == null ? Parameters : Slots<Type>(input);
            input = output = 0;
            for (int i=0; i<args.Length; ++i)
            {
                var p = args[i];
                var type = Parameters[i] = p.ParameterType;
                bool pureOut = IsPureOut(p);
                bool readOnlyIn = IsReadOnlyIn(p);
                if (IsOutputByRef(p))
                {
                    Out[output++] = i;
                    Ref[i] = -1;
                    if (pureOut) continue;
                    type = type.GetElementType();
                    if (CopyByValue.IsStruct(type) && type != typeof(decimal) && Nullable.GetUnderlyingType(type) == null)
                        Ref[i] = input;
                }
                else if (readOnlyIn)
                {
                    type = type.GetElementType();
                }
                if (Rest != null && i == args.Length-1) type = Rest;
                if (!sharedOrder) In[input] = i;
                Inputs[input] = type;
                Packed[input] = type.IsValueType && !type.IsPrimitive;
                if (p.IsOptional)
                {
                    Optional[input] = true;
                    var value = Defaults[input] = Default(p);
                    if (value != null && !(value is string || value is decimal || value is DateTime ||
                        value is Missing || value.GetType().IsPrimitive || value.GetType().IsEnum))
                        cacheable = false;
                }
                ++input;
            }
            Void = method is MethodInfo info && info.ReturnType == typeof(void);
            Unary = method.IsStatic && method.IsSpecialName && args.Length == 1 &&
                method.Name.StartsWith("op_",StringComparison.Ordinal);
            XZDiagnostics.Analyzed();
        }
    }
}
