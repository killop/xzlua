using System;
using System.Reflection;
using Lua = XLua.LuaDLL.Lua;

namespace XLua
{
    public static partial class XZDiagnostics
    {
        public static long Selections, Typed, Reflected, Prepared;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void PreparedGroup() { Prepared++; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Selected(bool direct)
        {
            Selections++;
            if (direct) Typed++;
            else Reflected++;
        }
    }

    // This is the same declaration that owns xLua's parameter readers and writers.
    // No signature factory or VM entry selects an overload.
    public partial class OverloadMethodWrap
    {
        // -1 also covers optional arguments and params whose arity varies.
        internal int FixedTop { get; private set; } = -1;
        Type[] inputTypes;
        bool[] packed;
        bool numbersOnly;
        bool singleInteger;
        SignatureCalls.Invoke direct;
        internal Func<int, int, int> Scalar { get; private set; }

        void Prepare(ParameterInfo[] parameters)
        {
            inputTypes = new Type[inPosArray.Length];
            packed = new bool[inPosArray.Length];
            for (int i = 0; i < inputTypes.Length; ++i)
            {
                Type p = parameters[inPosArray[i]].ParameterType;
                inputTypes[i] = paramsType != null && i == inputTypes.Length - 1
                    ? paramsType : p.IsByRef ? p.GetElementType() : p;
                packed[i] = inputTypes[i].IsValueType && !inputTypes[i].IsPrimitive;
            }

            if (HasDefalutValue || paramsType != null) return;
            FixedTop = luaStackPosStart - 1 + inputTypes.Length;
            // ref and out can have the same CLR parameter type, but only a
            // pure output consumes no input slot. Never share those layouts.
            if (outPosArray.Length != 0 && (method.IsStatic || parameters.Length != 2 ||
                outPosArray.Length != 1 || outPosArray[0] != 1 || inPosArray.Length != 1)) return;
            direct = SignatureCalls.Prepare(translator, method, parameters);
            if (direct == null) return;
            numbersOnly = true;
            foreach (var check in checkArray)
                if (!ReferenceEquals(check, ObjectCheckers.Number)) { numbersOnly = false; break; }
            singleInteger = numbersOnly && inputTypes.Length == 1 && inputTypes[0] == typeof(int);
            if (method.IsStatic && method is MethodInfo m &&
                m.ReturnType == typeof(int) && inputTypes.Length == 2 &&
                inputTypes[0] == typeof(int) && inputTypes[1] == typeof(int))
                Scalar = (Func<int, int, int>)Delegate.CreateDelegate(typeof(Func<int, int, int>), m);
        }

        // Only inspect tags and values. Conversion and temporary reference creation
        // happen after the winner is known. Equal scores preserve xLua's order.
        static bool IsInt32(IntPtr state, int index)
        {
            if (!Lua.lua_isinteger(state, index)) return false;
            long n = Lua.lua_toint64(state, index);
            return n >= int.MinValue && n <= int.MaxValue;
        }

        static int Cost(IntPtr L, int index, Type type)
        {
            if (type == typeof(object)) return 8;
            if (type == typeof(int) || type == typeof(double) || type == typeof(float))
            {
                bool integer = IsInt32(L, index);
                if (type == typeof(int)) return integer ? 0 : 3;
                return (integer ? 1 : 0) + (type == typeof(float) ? 1 : 0);
            }
            return 0;
        }

        internal int Match(IntPtr L, int top, bool rank)
        {
            int pos = luaStackPosStart, cost = paramsType == null ? 0 : 2;
            if (top < pos - 1) return -1;
            // Only fold a fixed plan whose actual checkers are all the built-in
            // numeric checker. Zero is the best rank, including for tied overloads.
            if (numbersOnly && top == FixedTop)
            {
                if (rank && singleInteger && IsInt32(L, top)) return 0;
                if (!rank)
                {
                    for (int i = pos; i <= top; ++i)
                        if (!ObjectCheckers.IsNumber(L, i)) return -1;
                    return 0;
                }
            }
            if (direct == null && targetNeeded && !(targetType.IsValueType() || typeof(Delegate).IsAssignableFrom(targetType))
                && !targetType.IsInstanceOfType(translator.SafeGetCSObj(L, 1))) return -1;
            for (int i = 0; i < checkArray.Length; i++)
            {
                bool rest = i == checkArray.Length - 1 && paramsType != null;
                if (pos > top)
                {
                    if (!rest && !isOptionalArray[i]) return -1;
                    ++cost;
                    continue;
                }
                do
                {
                    // Packed struct userdata already has an exact type id. Asking
                    // the generic object checker to unpack it here would box it.
                    var input = inputTypes[i];
                    if (!(packed[i] && translator.GetTypeOf(L, pos) == input) && !checkArray[i](L, pos))
                        return -1;
                    if (rank) cost += Cost(L, pos, inputTypes[i]);
                    ++pos;
                } while (rest && pos <= top);
            }
            return pos == top + 1 ? cost : -1;
        }

        public bool Check(IntPtr L) => Match(L, Lua.lua_gettop(L), false) >= 0;

        public int Call(IntPtr L)
        {
            XZDiagnostics.Selected(direct != null);
            if (direct != null) return direct(L);
            // Each nested reflection call borrows an independent frame.
            var frame = args ?? new object[argumentCount];
            args = null;
            try { return Reflect(L, frame); }
            finally
            {
                Array.Clear(frame, 0, frame.Length);
                args = frame;
            }
        }

        int argumentCount;
    }

    public partial class MethodWrapsCache
    {
        internal void PrepareGroup(System.Collections.Generic.List<OverloadMethodWrap> group)
        {
            foreach (var candidate in group) candidate.Init(objCheckers, objCasters);
        }
    }

    public partial class MethodWrap
    {
        // Snapshot all candidates at registration, but construct converters
        // and open delegates only if this group is actually selected from Lua.
        // Public callers supplying initialized overloads have no pending owner.
        internal MethodWrapsCache pending;
        bool preparing;
        partial void OnPrepared(IntPtr state);

        void PrepareGroup(IntPtr state)
        {
            if (preparing) throw new InvalidOperationException("Recursive binding of " + methodName);
            preparing = true;
            try
            {
                pending.PrepareGroup(overloads);
                OnPrepared(state);
                pending = null;
                XZDiagnostics.PreparedGroup();
            }
            finally { preparing = false; }
        }

        internal Func<int, int, int> Scalar => overloads.Count == 1 ? overloads[0].Scalar : null;

        OverloadMethodWrap Select(IntPtr L)
        {
            if (pending != null) PrepareGroup(L);
            int top = Lua.lua_gettop(L);
            if (overloads.Count == 1)
            {
                var only = overloads[0];
                if (only.FixedTop >= 0 && only.FixedTop != top) return null;
                return only.Match(L, top, false) >= 0 ? only : null;
            }
            // Only compare conversion costs if two shapes can consume this
            // stack. The sole remaining candidate still checks every input.
            int compatible = 0;
            for (int i = 0; i < overloads.Count && compatible < 2; ++i)
            {
                int fixedTop = overloads[i].FixedTop;
                if (fixedTop < 0 || fixedTop == top) ++compatible;
            }
            int best = int.MaxValue;
            OverloadMethodWrap selected = null;
            for (int i = 0; i < overloads.Count; ++i)
            {
                var candidate = overloads[i];
                if (candidate.FixedTop >= 0 && candidate.FixedTop != top) continue;
                int score = candidate.Match(L, top, compatible > 1);
                if (score >= 0 && score < best)
                {
                    selected = candidate;
                    best = score;
                    if (score == 0) break;
                }
            }
            return selected;
        }
    }

    public partial class ObjectTranslator
    {
        partial void RegisterScalar(IntPtr L, int slot, MethodWrap method);
    }
}
