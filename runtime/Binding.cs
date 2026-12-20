#if USE_UNI_LUA
#error XZLua (com.funplus.xzlua) requires native C/C++ LuaVM plugins and does not support USE_UNI_LUA. Remove USE_UNI_LUA from Scripting Define Symbols.
#endif
#if XLUA_GENERAL
#error XZLua runtime (com.funplus.xzlua) targets Unity and does not support XLUA_GENERAL. Only Editor/Hotfix.cs supports standalone XLUA_GENERAL compilation for XLuaHotfixInject.exe.
#endif
using System;
using System.Globalization;
using System.Reflection;
using Lua = XLua.LuaDLL.Lua;

namespace XLua
{
    /// <summary>Process-wide runtime feature toggles (snapshotted when each LuaEnv is created).</summary>
    public static class XZRuntimeOptions
    {
        static volatile bool enableNativeFastPath = true;

        /// <summary>Set to false before creating a LuaEnv to force the pure managed C# path
        /// (remote kill-switch / canary rollback without rebuilding).</summary>
        public static bool EnableNativeFastPath
        {
            get => enableNativeFastPath;
            set => enableNativeFastPath = value;
        }

#if UNITY_EDITOR && UNITY_2019_3_OR_NEWER && !XLUA_GENERAL
        [UnityEngine.RuntimeInitializeOnLoadMethod(UnityEngine.RuntimeInitializeLoadType.SubsystemRegistration)]
        static void ResetForPlayMode()
        {
            enableNativeFastPath = true;
            XZDiagnostics.Reset();
            MethodDescription.Reset();
            ObjectTranslatorPool.Instance.ResetForPlayMode();
            DelegateBridge.DelegateBridgeList = new DelegateBridge[0];
        }
#endif
    }

    public partial class LuaEnv
    {
        // xLua normally lets the element caster coerce scalar params arguments.
        // Set per environment to require exact tags even in the variadic tail.
        public bool StrictParams { get; set; }

        /// <summary>True when this LuaEnv passed ABI self-probe and is running native fast paths.</summary>
        public bool NativeFastPathActive => translator != null && translator.NativeBindingActive;
    }

    public static partial class XZDiagnostics
    {
        public static long ArityGroups, ArityBytes, ArityLookups;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Indexed(int bytes) { ++ArityGroups; ArityBytes += bytes; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Bucket() { ++ArityLookups; }

        public static long Analyses, MetadataHits, MetadataEntries, MetadataEvictions;
        public static long UnsupportedShape, MissingBinding, UnsupportedPlatform, InvocationErrors;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Analyzed() { System.Threading.Interlocked.Increment(ref Analyses); }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void MetadataHit() { System.Threading.Interlocked.Increment(ref MetadataHits); }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void PublishedDescription(bool replaced)
        {
            if (replaced) System.Threading.Interlocked.Increment(ref MetadataEvictions);
            else System.Threading.Interlocked.Increment(ref MetadataEntries);
        }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Unsupported() { ++UnsupportedShape; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Missing() { ++MissingBinding; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Unavailable() { ++UnsupportedPlatform; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void FailedCall() { ++InvocationErrors; }

        public static long ReusedInputs;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void ReusedInput() { ReusedInputs++; }

        public static long Selections, Typed, Reflected, Prepared, FieldBinds, EventBinds, ConstructorBinds, Candidates;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void BoundCandidate() { Candidates++; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void BoundField() { FieldBinds++; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void BoundEvent() { EventBinds++; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void BoundConstructor() { ConstructorBinds++; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void PreparedGroup() { Prepared++; }
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void Selected(bool direct)
        {
            Selections++;
            if (direct) Typed++;
            else Reflected++;
        }

        internal static void Reset()
        {
            ArityGroups = ArityBytes = ArityLookups = 0;
            Analyses = MetadataHits = MetadataEntries = MetadataEvictions = 0;
            UnsupportedShape = MissingBinding = UnsupportedPlatform = InvocationErrors = 0;
            ReusedInputs = 0;
            Selections = Typed = Reflected = Prepared = FieldBinds = EventBinds = ConstructorBinds = Candidates = 0;
            AliasHits = 0;
            DeferredNames = ResolvedNames = 0;
        }
    }

    public partial class ObjectTranslator
    {
        internal bool NativeBindingActive
        {
            get
            {
                bool active = false;
                QueryNativeBinding(ref active);
                return active;
            }
        }
        partial void QueryNativeBinding(ref bool active);

        internal struct InputLayout
        {
            internal Type[] Types;
            internal bool[] Packed;
            internal ObjectCheck[] Checks;
            internal ObjectCast[] Casts;
        }
        internal InputLayout lastInput;
    }

    // This is the same declaration that owns xLua's parameter readers and writers.
    // No signature factory or VM entry selects an overload.
    public partial class OverloadMethodWrap
    {
        // -1 also covers optional arguments and params whose arity varies.
        internal int FixedTop { get; private set; } = -1;
        internal int FixedParamCount => paramsType != null ? inputTypes.Length - 1 : inputTypes.Length;
        internal bool AcceptsArity(int top) =>
            FixedTop >= 0 ? top == FixedTop : (top >= MinTop && top <= MaxTop);
        // The matcher consumes only input slots. Counting from the last
        // required input also handles optional inputs followed by params.
        internal int MaxTop => paramsType != null ? int.MaxValue : luaStackPosStart - 1 + inputTypes.Length;
        internal int MinTop
        {
            get
            {
                if (FixedTop >= 0) return FixedTop;
                int count = inputTypes.Length - (paramsType == null ? 0 : 1);
                while (count > 0 && HasDefalutValue && isOptionalArray[count-1]) --count;
                return luaStackPosStart - 1 + count;
            }
        }

        Type[] inputTypes;
        Type paramsArrayType;
        bool[] packed;
        bool numbersOnly;
        // Bound only for ordinary object readers. A prefix of pooled inputs
        // can be read without executing any converter or entering user code.
        int reusable;
        internal bool ReusesInputs => reusable != 0;
        bool singleInteger;
        bool unaryOperator;
        int omittedOutputs;
        int boundCodecVersion;
        SignatureCalls.Invoke direct;
        internal Func<int, int, int> Scalar { get; private set; }
        internal ObjectTranslator OwnerTranslator => translator;
        internal bool NeedsCodecRebind => translator != null && boundCodecVersion != translator.codecVersion;
        internal SignatureCalls.Invoke DirectInvoke => direct;
        internal int StackPosStart => luaStackPosStart;
        internal bool IsNumbersOnly => numbersOnly;
        internal int ReusableCount => reusable;
        internal ObjectCheck[] FastChecks => checkArray;
        internal Type[] FastInputTypes => inputTypes;
        internal bool[] FastPacked => packed;

        internal bool TryGetDirectParamsArray(IntPtr L, int pos, int top, out Array array)
        {
            array = null;
            if (pos != top || paramsArrayType == null || Lua.lua_type(L, pos) != LuaTypes.LUA_TUSERDATA)
                return false;
            if (translator.SafeGetCSObj(L, pos) is Array candidate && paramsArrayType.IsInstanceOfType(candidate))
            {
                array = candidate;
                return true;
            }
            return false;
        }

        internal Array ReadParamsArgument(IntPtr L, int pos, int top)
        {
            if (TryGetDirectParamsArray(L, pos, top, out var directArr))
                return translator.HasCustomCaster(paramsArrayType)
                    ? (Array)translator.GetObject(L, pos, paramsArrayType)
                    : directArr;
            return translator.GetParams(L, pos, paramsType);
        }

        internal void RebindCodecs()
        {
            if (translator == null) return;
            boundCodecVersion = translator.codecVersion;
            var checkers = translator.objectCheckers;
            var casters = translator.objectCasters;
            var newChecks = inputTypes.Length == 0 ? Array.Empty<ObjectCheck>() : new ObjectCheck[inputTypes.Length];
            var newCasts = inputTypes.Length == 0 ? Array.Empty<ObjectCast>() : new ObjectCast[inputTypes.Length];
            for (int i = 0; i < inputTypes.Length; ++i)
            {
                newChecks[i] = checkers.GetChecker(inputTypes[i]);
                newCasts[i] = casters.GetCaster(inputTypes[i]);
            }
            checkArray = newChecks;
            castArray = newCasts;
            reusable = 0;
            numbersOnly = false;
            singleInteger = false;
            direct = null;
            Scalar = null;
            Prepare(MethodDescription.Describe(method));
            if (direct == null && args == null)
                args = argumentCount == 0 ? Array.Empty<object>() : new object[argumentCount];
        }

        void BindInputs(ObjectCheckers checkers, ObjectCasters casters)
        {
            var description = MethodDescription.Describe(method);
            inPosArray = description.In;
            outPosArray = description.Out;
            refPos = description.Ref;
            isOptionalArray = description.Optional;
            HasDefalutValue = isOptionalArray != null;
            defaultValueArray = description.Defaults;
            isVoid = description.Void;
            paramsType = description.Rest;
            paramsArrayType = description.Rest != null ? description.Parameters[description.Parameters.Length - 1] : null;
            inputTypes = description.Inputs;
            packed = description.Packed;
            argumentCount = description.Parameters.Length;
            boundCodecVersion = translator.codecVersion;
            if (inputTypes.Length == 1)
            {
                var type = inputTypes[0];
                var check = checkers.GetChecker(type);
                var cast = casters.GetCaster(type);
                // A custom caster may have been replaced since the previous
                // binding. Only reuse the exact immutable converter snapshot.
                ref var last = ref translator.lastInput;
                if (last.Types == null || last.Types[0] != type ||
                    !ReferenceEquals(last.Checks[0],check) || !ReferenceEquals(last.Casts[0],cast))
                    last = new ObjectTranslator.InputLayout { Types = inputTypes, Packed = packed,
                        Checks = new[] { check }, Casts = new[] { cast } };
                inputTypes = last.Types;
                packed = last.Packed;
                checkArray = last.Checks;
                castArray = last.Casts;
            }
            else
            {
                checkArray = inputTypes.Length == 0 ? Array.Empty<ObjectCheck>() : new ObjectCheck[inputTypes.Length];
                castArray = inputTypes.Length == 0 ? Array.Empty<ObjectCast>() : new ObjectCast[inputTypes.Length];
                for (int i=0; i<inputTypes.Length; ++i)
                {
                    checkArray[i] = checkers.GetChecker(inputTypes[i]);
                    castArray[i] = casters.GetCaster(inputTypes[i]);
                }
            }
            Prepare(description);
            if (direct == null) args = argumentCount == 0 ? Array.Empty<object>() : new object[argumentCount];
        }

        // Bind the same first Lua slot for static and instance signatures.
        internal object FirstReader<T>() =>
            luaStackPosStart > 1 && translator.PlainReceiver(typeof(T)) ? (object)translator : Reader<T>(1);

        // Compile readers once from the same input map used for reflection.
        // A missing optional argument and a present Lua nil are distinct.
        internal Func<IntPtr,int,T> Reader<T>(int position)
        {
            int input = position - luaStackPosStart;
            if (input < 0)
            {
                var receiver = translator.Reader<T>(true, out bool plain);
                if (!plain) reusable = -1; // A custom receiver may call back into Lua.
                return receiver;
            }
            if (paramsType != null && input == inputTypes.Length-1)
                return (state,slot) => (T)(object)ReadParamsArgument(state, slot, Lua.lua_gettop(state));
            if (HasDefalutValue && isOptionalArray[input])
            {
                object value = defaultValueArray[input];
                T fallback = value == null ? default(T) : (T)value;
                var cast = castArray[input];
                return (state,slot) => slot > Lua.lua_gettop(state) ? fallback : (T)cast(state,slot,null);
            }
            var reader = translator.Reader<T>(false, out bool ordinary);
            if (input == reusable && ordinary && typeof(T) == inputTypes[input] && !typeof(T).IsValueType &&
                checkArray[input].Target is InputCheck)
                ++reusable;
            return reader;
        }

        void Prepare(MethodDescription description)
        {
            bool variable = HasDefalutValue || paramsType != null;
            if (variable)
            {
                // Constructors and ref/out need the original argument frame.
                if (method.IsConstructor || outPosArray.Length != 0 ||
                    (HasDefalutValue && Array.IndexOf(defaultValueArray, Missing.Value) >= 0))
                {
                    XZDiagnostics.Unsupported();
                    return;
                }
            }
            else FixedTop = luaStackPosStart - 1 + inputTypes.Length;
            omittedOutputs = argumentCount - inputTypes.Length;
            unaryOperator = description.Unary;
            // Only a pure output consumes no input slot.
            if (outPosArray.Length != 0 && (method.IsStatic || argumentCount != 2 ||
                outPosArray.Length != 1 || outPosArray[0] != 1 || inPosArray.Length != 1))
            {
                XZDiagnostics.Unsupported();
                return;
            }
            direct = SignatureCalls.Prepare(translator, method, description.Parameters, this);
            if (direct == null || variable || reusable < 0) reusable = 0;
            if (direct == null || variable) return;
            numbersOnly = true;
            foreach (var check in checkArray)
                if (!ReferenceEquals(check, ObjectCheckers.Number)) { numbersOnly = false; break; }
            singleInteger = numbersOnly && inputTypes.Length == 1 && inputTypes[0] == typeof(int);
            if (method.IsStatic && method is MethodInfo m &&
                m.ReturnType == typeof(int) && inputTypes.Length == 2 &&
                inputTypes[0] == typeof(int) && inputTypes[1] == typeof(int) &&
                translator.UsesDefaultCodec(typeof(int)))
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

        static bool FitsRange(long n, long min, long max) => n >= min && n <= max;

        static bool FitsDoubleRange(double d, double min, double max) => !double.IsNaN(d) && d >= min && d <= max;

        // Exact 2^96 boundary: any IEEE-754 double with |d| >= 2^96 throws OverflowException on (decimal)d,
        // while every double with |d| < 2^96 fits within decimal.MinValue..decimal.MaxValue.
        const double DecimalOverflowBound = 79228162514264337593543950336.0;

        static int Cost(IntPtr L, int index, Type type, ObjectTranslator translator,
            out bool impossible, out bool lossy, out bool inexactFloat)
        {
            impossible = false;
            lossy = false;
            inexactFloat = false;
            bool isNullable = Nullable.GetUnderlyingType(type) != null;
            type = Nullable.GetUnderlyingType(type) ?? type;
            if (type == typeof(object)) return 8;
            if (type == typeof(IntPtr) && !isNullable && Lua.lua_isnil(L, index)) return 7;
            if (Lua.lua_isnil(L, index)) return 0;
            if (type == typeof(IntPtr))
                return Lua.lua_type(L, index) == LuaTypes.LUA_TLIGHTUSERDATA ? 0 : 7;
            bool isInt = Lua.lua_isinteger(L, index);
            if (type == typeof(double))
                return isInt ? 1 : 0;
            if (type == typeof(float))
            {
                if (!isInt)
                {
                    double d = Lua.lua_tonumber(L, index);
                    if (!double.IsNaN(d) && !double.IsInfinity(d))
                    {
                        if (d < -float.MaxValue || d > float.MaxValue || (d != 0.0 && (float)d == 0.0f))
                        {
                            lossy = true;
                            return 6;
                        }
                        if ((double)(float)d != d)
                        {
                            inexactFloat = true;
                            return 5;
                        }
                    }
                    return 1;
                }
                long n = Lua.lua_toint64(L, index);
                float fn = (float)n;
                if (fn >= 9223372036854775808.0f || (long)fn != n)
                {
                    inexactFloat = true;
                    return 5;
                }
                return 2;
            }
            if (type == typeof(decimal))
            {
                if (!isInt && Lua.lua_isnumber(L, index))
                {
                    double d = Lua.lua_tonumber(L, index);
                    if (double.IsNaN(d) || double.IsInfinity(d) || d <= -DecimalOverflowBound || d >= DecimalOverflowBound)
                    {
                        impossible = true;
                        lossy = true;
                        return 6;
                    }
                    if (d != 0.0 && Math.Abs(d) < 1e-27 && (decimal)d == 0m)
                    {
                        lossy = true;
                        return 6;
                    }
                }
                return Lua.lua_isnumber(L, index) ? 3 : 0;
            }
            if (type == typeof(int))
            {
                if (isInt)
                {
                    if (FitsRange(Lua.lua_toint64(L, index), int.MinValue, int.MaxValue)) return 0;
                    lossy = true;
                    return 6;
                }
                double d = Lua.lua_tonumber(L, index);
                if (FitsDoubleRange(d, int.MinValue, int.MaxValue) && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (type == typeof(long))
            {
                if (isInt) return FitsRange(Lua.lua_toint64(L, index), int.MinValue, int.MaxValue) ? 1 : 0;
                double d = Lua.lua_tonumber(L, index);
                if (!double.IsNaN(d) && d >= -9223372036854775808.0 && d < 9223372036854775808.0 && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (type == typeof(ulong))
            {
                if (isInt)
                {
                    long n = Lua.lua_toint64(L, index);
                    if (n < 0)
                    {
                        lossy = true;
                        return 6;
                    }
                    return n <= int.MaxValue ? 1 : 0;
                }
                double d = Lua.lua_tonumber(L, index);
                if (!double.IsNaN(d) && d >= 0.0 && d < 18446744073709551616.0 && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (type == typeof(uint))
            {
                if (isInt)
                {
                    if (FitsRange(Lua.lua_toint64(L, index), 0, uint.MaxValue)) return 1;
                    lossy = true;
                    return 6;
                }
                double d = Lua.lua_tonumber(L, index);
                if (FitsDoubleRange(d, 0.0, uint.MaxValue) && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (type == typeof(ushort) || type == typeof(char))
            {
                if (isInt)
                {
                    if (FitsRange(Lua.lua_toint64(L, index), 0, ushort.MaxValue)) return 1;
                    lossy = true;
                    return 6;
                }
                double d = Lua.lua_tonumber(L, index);
                if (FitsDoubleRange(d, 0.0, ushort.MaxValue) && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (type == typeof(byte))
            {
                if (isInt)
                {
                    if (FitsRange(Lua.lua_toint64(L, index), 0, byte.MaxValue)) return 1;
                    lossy = true;
                    return 6;
                }
                double d = Lua.lua_tonumber(L, index);
                if (FitsDoubleRange(d, 0.0, byte.MaxValue) && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (type == typeof(short))
            {
                if (isInt)
                {
                    if (FitsRange(Lua.lua_toint64(L, index), short.MinValue, short.MaxValue)) return 1;
                    lossy = true;
                    return 6;
                }
                double d = Lua.lua_tonumber(L, index);
                if (FitsDoubleRange(d, short.MinValue, short.MaxValue) && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (type == typeof(sbyte))
            {
                if (isInt)
                {
                    if (FitsRange(Lua.lua_toint64(L, index), sbyte.MinValue, sbyte.MaxValue)) return 1;
                    lossy = true;
                    return 6;
                }
                double d = Lua.lua_tonumber(L, index);
                if (FitsDoubleRange(d, sbyte.MinValue, sbyte.MaxValue) && Math.Truncate(d) == d) return 4;
                lossy = true;
                return 6;
            }
            if (translator != null && Lua.lua_type(L, index) == LuaTypes.LUA_TUSERDATA)
            {
                object val = translator.SafeGetCSObj(L, index);
                if (val is RawObject raw) val = raw.Target;
                Type actual = val != null ? val.GetType() : translator.GetTypeOf(L, index);
                if (actual != null && actual != type)
                {
                    if (type.IsArray && actual.IsArray && type.GetArrayRank() == actual.GetArrayRank())
                        return ReferenceConversionCost(actual.GetElementType(), type.GetElementType());
                    return ReferenceConversionCost(actual, type);
                }
            }
            return 0;
        }

        // Lua passes its unary operand twice to the metamethod. xLua also
        // accepts trailing placeholders for pure outputs, never for ref inputs.
        internal bool AcceptsTail(IntPtr L, int top)
        {
            if (FixedTop < 0 || top <= FixedTop) return false;
            if (top - FixedTop <= omittedOutputs) return true;
            return unaryOperator && top == 2 && Lua.lua_rawequal(L, 1, 2) != 0;
        }

        internal bool HasClassReceiver(IntPtr L)
        {
            if (luaStackPosStart != 1 || !Lua.lua_istable(L, 1)) return false;
            // Compare the registered table itself, not a user-provided field.
            int top = Lua.lua_gettop(L);
            try
            {
                Utils.LoadCSTable(L, targetType);
                return Lua.lua_rawequal(L, 1, -1) != 0;
            }
            finally { Lua.lua_settop(L, top); }
        }

        bool CanCoerceElement(IntPtr L, int pos, int i)
        {
            if (translator.luaEnv.StrictParams) return false;
            var tag = Lua.lua_type(L, pos);
            return (tag == LuaTypes.LUA_TNUMBER && paramsType == typeof(string)) ||
                   (tag == LuaTypes.LUA_TSTRING && ReferenceEquals(checkArray[i], ObjectCheckers.Number));
        }

        static bool IsRelaxedInteger(Type core) =>
            core == typeof(int) || core == typeof(long) || core == typeof(uint) || core == typeof(ulong) ||
            core == typeof(short) || core == typeof(ushort) || core == typeof(byte) || core == typeof(sbyte) ||
            core == typeof(char);

        static bool IsRelaxedFloat(Type core) =>
            core == typeof(float) || core == typeof(double);

        bool CanCoerceRelaxed(IntPtr L, int pos, Type targetType, bool present)
        {
            if (targetType == null) return false;
            if (!present || Lua.lua_isnil(L, pos))
            {
                return targetType == typeof(bool) || targetType == typeof(string) ||
                       !targetType.IsValueType() || Nullable.GetUnderlyingType(targetType) != null ||
                       targetType.IsPrimitive();
            }
            var tag = Lua.lua_type(L, pos);
            var core = Nullable.GetUnderlyingType(targetType) ?? targetType;
            if (core == typeof(bool)) return true;
            if (targetType == typeof(string) && tag == LuaTypes.LUA_TNUMBER) return true;
            if (tag == LuaTypes.LUA_TSTRING)
            {
                if (IsRelaxedFloat(core))
                {
                    string s = Lua.lua_tostring(L, pos);
                    return s != null && double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out double dv) && !double.IsNaN(dv);
                }
                if (IsRelaxedInteger(core))
                {
                    string s = Lua.lua_tostring(L, pos);
                    if (s == null) return false;
                    return core == typeof(ulong)
                        ? ulong.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out _)
                        : long.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out _);
                }
                if (typeof(UnityEngine.Object).IsAssignableFrom(targetType))
                {
                    IntPtr ptr = Lua.lua_tolstring(L, pos, out IntPtr len);
                    return ptr != IntPtr.Zero && len == IntPtr.Zero;
                }
            }
            if (core.IsEnum() && !(tag == LuaTypes.LUA_TUSERDATA && translator.HasCustomOp(core)) &&
                ObjectCasters.CanReadEnumKey(L, pos, core))
            {
                return true;
            }
            return false;
        }

        internal bool TryMatchRelaxed(IntPtr L, int top, bool allowArityAdjust, out int adjustedTop)
        {
            adjustedTop = top;
            if (targetNeeded)
            {
                if (top < 1) return false;
                if (!(targetType.IsValueType() || typeof(Delegate).IsAssignableFrom(targetType)))
                {
                    if (!targetType.IsInstanceOfType(translator.SafeGetCSObj(L, 1))) return false;
                }
                else
                {
                    var receiverCheck = translator.objectCheckers.GetChecker(targetType);
                    if (receiverCheck == null || !receiverCheck(L, 1)) return false;
                }
            }
            if (allowArityAdjust)
            {
                if (FixedTop >= 0) adjustedTop = FixedTop;
                else if (top < MinTop) adjustedTop = MinTop;
                else if (top > MaxTop) adjustedTop = MaxTop;
            }
            else if (!AcceptsArity(top))
            {
                return false;
            }

            int pos = luaStackPosStart;
            for (int i = 0; i < checkArray.Length; ++i)
            {
                bool rest = i == checkArray.Length - 1 && paramsType != null;
                if (pos > adjustedTop)
                {
                    if (!rest && (!HasDefalutValue || !isOptionalArray[i])) return false;
                    continue;
                }
                if (rest && pos <= top && TryGetDirectParamsArray(L, pos, adjustedTop, out _))
                {
                    ++pos;
                    continue;
                }
                do
                {
                    bool present = pos <= top;
                    if (present)
                    {
                        var input = inputTypes[i];
                        if (!(packed[i] && translator.GetTypeOf(L, pos) == input) &&
                            !checkArray[i](L, pos) &&
                            !CanCoerceRelaxed(L, pos, input, true))
                            return false;
                    }
                    else if (!CanCoerceRelaxed(L, pos, inputTypes[i], false))
                    {
                        return false;
                    }
                    ++pos;
                } while (rest && pos <= adjustedTop);
            }
            return pos == adjustedTop + 1;
        }

        static int ReferenceConversionCost(Type actual, Type target)
        {
            if (actual == target) return 0;
            if (target == typeof(object)) return 8;
            if (target.IsInterface) return 4;
            int depth = 1;
            for (var cur = actual?.BaseType; cur != null && cur != typeof(object); cur = cur.BaseType)
            {
                if (cur == target) return Math.Min(depth, 7);
                ++depth;
            }
            return 4;
        }

        internal struct MatchRank
        {
            internal int ConsumedInputs;
            internal int Impossible;
            internal int Lossy;
            internal int InexactFloat;
            internal int Coerced;
            internal int Expanded;
            internal int Omitted;
            internal int Score;
            internal bool DirectParams;
            internal bool HasNilOrNullable;
        }

        internal Type IndexerKeyType => inputTypes != null && inputTypes.Length > 0 ? inputTypes[0] : null;

        internal Type EffectiveParamType(int argIndex, bool directParams)
        {
            int last = inputTypes.Length - 1;
            if (paramsType != null && argIndex >= last)
                return directParams ? paramsArrayType : paramsType;
            return inputTypes[argIndex];
        }

        internal static bool IsMoreSpecificTarget(Type candidate, Type other)
        {
            if (candidate == null || other == null || candidate == other) return false;
            var c = Nullable.GetUnderlyingType(candidate) ?? candidate;
            var o = Nullable.GetUnderlyingType(other) ?? other;
            if (c == o) return false;
            return o.IsAssignableFrom(c) && !c.IsAssignableFrom(o);
        }

        int ArgCost(IntPtr L, int slot, int argIndex, bool directParams)
        {
            if (paramsType != null && directParams && argIndex == inputTypes.Length - 1)
            {
                if (translator.SafeGetCSObj(L, slot) is Array arr)
                    return ReferenceConversionCost(arr.GetType().GetElementType(), paramsType);
                return 0;
            }
            return Cost(L, slot, EffectiveParamType(argIndex, directParams), translator, out _, out _, out _);
        }

        internal static bool IsBetterMatch(IntPtr L, int top,
            OverloadMethodWrap cand, in MatchRank candRank,
            OverloadMethodWrap best, in MatchRank bestRank)
        {
            if (candRank.ConsumedInputs != bestRank.ConsumedInputs) return candRank.ConsumedInputs > bestRank.ConsumedInputs;
            if (candRank.Impossible != bestRank.Impossible) return candRank.Impossible < bestRank.Impossible;
            if (candRank.Lossy != bestRank.Lossy) return candRank.Lossy < bestRank.Lossy;
            if (candRank.Coerced != bestRank.Coerced) return candRank.Coerced < bestRank.Coerced;

            int start = cand.luaStackPosStart;
            if (start == best.luaStackPosStart)
            {
                bool candBetter = false;
                bool bestBetter = false;
                for (int pos = start; pos <= top; ++pos)
                {
                    int argIdx = pos - start;
                    var tCand = cand.EffectiveParamType(argIdx, candRank.DirectParams);
                    var tBest = best.EffectiveParamType(argIdx, bestRank.DirectParams);
                    if (tCand == tBest) continue;
                    bool isNil = Lua.lua_isnil(L, pos);
                    if (!isNil && Nullable.GetUnderlyingType(tBest) == tCand)
                    {
                        candBetter = true;
                    }
                    else if (!isNil && Nullable.GetUnderlyingType(tCand) == tBest)
                    {
                        bestBetter = true;
                    }
                    else if (IsMoreSpecificTarget(tCand, tBest))
                    {
                        candBetter = true;
                    }
                    else if (IsMoreSpecificTarget(tBest, tCand))
                    {
                        bestBetter = true;
                    }
                    else
                    {
                        int cCand = cand.ArgCost(L, pos, argIdx, candRank.DirectParams);
                        int cBest = best.ArgCost(L, pos, argIdx, bestRank.DirectParams);
                        if (cCand < cBest) candBetter = true;
                        else if (cBest < cCand) bestBetter = true;
                    }
                }
                if (candBetter != bestBetter) return candBetter;
            }

            if (candRank.InexactFloat != bestRank.InexactFloat) return candRank.InexactFloat < bestRank.InexactFloat;
            if (candRank.Expanded != bestRank.Expanded) return candRank.Expanded < bestRank.Expanded;
            if (candRank.Omitted != bestRank.Omitted) return candRank.Omitted < bestRank.Omitted;
            if (candRank.Expanded != 0 && cand.FixedParamCount != best.FixedParamCount)
                return cand.FixedParamCount > best.FixedParamCount;
            return candRank.Score < bestRank.Score;
        }

        internal int Match(IntPtr L, int top, bool rank, ref SignatureCalls.Inputs values, bool single = false)
            => Match(L, top, rank, ref values, out _, single);

        internal int Match(IntPtr L, int top, bool rank, ref SignatureCalls.Inputs values, out MatchRank matchRank, bool single = false)
        {
            matchRank = default;
            int pos = luaStackPosStart, cost = 0;
            if (top < pos - 1) return -1;
            matchRank.ConsumedInputs = top - (pos - 1);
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
            int available = reusable;
            for (int i = 0; i < checkArray.Length; i++)
            {
                bool rest = i == checkArray.Length - 1 && paramsType != null;
                if (pos > top)
                {
                    if (!rest && (!HasDefalutValue || !isOptionalArray[i])) return -1;
                    if (rest) { matchRank.Expanded = 1; cost += 2; }
                    else { ++matchRank.Omitted; cost += 1; }
                    continue;
                }
                if (rest && TryGetDirectParamsArray(L, pos, top, out var directArr))
                {
                    matchRank.DirectParams = true;
                    if (rank && directArr != null)
                        cost += ReferenceConversionCost(directArr.GetType().GetElementType(), paramsType);
                    ++pos;
                    continue;
                }
                if (rest) { matchRank.Expanded = 1; cost += 2; }
                int first = pos;
                do
                {
                    // Packed struct userdata already has an exact type id. Asking
                    // the generic object checker to unpack it here would box it.
                    var input = inputTypes[i];
                    if (i < available)
                    {
                        if (!((InputCheck)checkArray[i].Target).Match(L,pos,out var value)) return -1;
                        // A non-pooled input needs conversion, which may re-enter
                        // Lua before the remaining slots are read.
                        if (value == null) available = 0;
                        else values.Save(pos,value);
                    }
                    else if (!(packed[i] && translator.GetTypeOf(L, pos) == input) && !checkArray[i](L, pos))
                    {
                        // For overloads xLua checks the first params element to
                        // choose the array type. Only the winner runs GetParams.
                        if (!rest || (pos == first && (!single || HasDefalutValue)) || !CanCoerceElement(L, pos, i)) return -1;
                        ++matchRank.Coerced;
                        cost += 16;
                    }
                    if (rank)
                    {
                        if (Lua.lua_isnil(L, pos) || Nullable.GetUnderlyingType(inputTypes[i]) != null)
                            matchRank.HasNilOrNullable = true;
                        cost += Cost(L, pos, inputTypes[i], translator, out bool argImpossible, out bool argLossy, out bool argInexactFloat);
                        if (argImpossible) ++matchRank.Impossible;
                        if (argLossy) ++matchRank.Lossy;
                        if (argInexactFloat) ++matchRank.InexactFloat;
                    }
                    ++pos;
                } while (rest && pos <= top);
            }
            if (pos != top + 1) return -1;
            matchRank.Score = cost;
            return cost;
        }

        internal bool MatchIndexerKey(IntPtr L, int top, bool rank, ref SignatureCalls.Inputs values,
            out int keyImpossible, out int keyLossy, out int keyScore)
        {
            keyImpossible = keyLossy = keyScore = 0;
            if (checkArray.Length != 2 || top != luaStackPosStart + 1) return false;
            if (direct == null && targetNeeded && !(targetType.IsValueType() || typeof(Delegate).IsAssignableFrom(targetType))
                && !targetType.IsInstanceOfType(translator.SafeGetCSObj(L, 1))) return false;
            int keyPos = luaStackPosStart;
            if (0 < reusable)
            {
                if (!((InputCheck)checkArray[0].Target).Match(L, keyPos, out var kVal)) return false;
                if (kVal != null) values.Save(keyPos, kVal);
            }
            else if (!(packed[0] && translator.GetTypeOf(L, keyPos) == inputTypes[0]) && !checkArray[0](L, keyPos))
                return false;
            if (rank)
            {
                keyScore = Cost(L, keyPos, inputTypes[0], translator, out bool kImp, out bool kLossy, out _);
                if (kImp) keyImpossible = 1;
                if (kLossy) keyLossy = 1;
            }
            return true;
        }

        internal bool MatchIndexerValue(IntPtr L, int top, ref SignatureCalls.Inputs values)
        {
            if (checkArray.Length != 2 || top != luaStackPosStart + 1) return false;
            int valPos = luaStackPosStart + 1;
            if (1 < reusable)
            {
                if (!((InputCheck)checkArray[1].Target).Match(L, valPos, out var vVal)) return false;
                if (vVal != null) values.Save(valPos, vVal);
                return true;
            }
            return (packed[1] && translator.GetTypeOf(L, valPos) == inputTypes[1]) || checkArray[1](L, valPos);
        }

        internal static int KeyRankCost(IntPtr L, int keyPos, Type keyType, ObjectTranslator translator, out int keyImpossible, out int keyLossy)
        {
            int score = Cost(L, keyPos, keyType, translator, out bool kImp, out bool kLossy, out _);
            keyImpossible = kImp ? 1 : 0;
            keyLossy = kLossy ? 1 : 0;
            return score;
        }

        public bool Check(IntPtr L)
        {
            SignatureCalls.Inputs unused = default;
            return Match(L, Lua.lua_gettop(L), false, ref unused) >= 0;
        }

        public int Call(IntPtr L) => Call(L, default);

        internal int Call(IntPtr L, in SignatureCalls.Inputs values)
        {
            XZDiagnostics.Selected(direct != null);
            if (direct != null) return direct(L, in values);
            return ReflectSelected(L);
        }

        int ReflectSelected(IntPtr L)
        {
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
        internal OverloadMethodWrap PrepareCandidate(Type owner, MethodBase member)
        {
            var candidate = new OverloadMethodWrap(translator,owner,member);
            candidate.Init(objCheckers,objCasters);
            XZDiagnostics.BoundCandidate();
            return candidate;
        }
    }

    public partial class MethodWrap
    {
        // Snapshot all candidates at registration, but construct converters
        // and open delegates only if this group is actually selected from Lua.
        // Public callers supplying initialized overloads have no pending owner.
        internal MethodWrapsCache pending;
        internal Type pendingType;
        MethodBase first;
        System.Collections.Generic.List<MethodBase> rest;
        bool preparing;

        // The common single-candidate case needs no candidate list at registration.
        internal void AddCandidate(MethodBase member)
        {
            if (first == null) first = member;
            else
            {
                if (rest == null) rest = new System.Collections.Generic.List<MethodBase>();
                rest.Add(member);
            }
        }

        enum FastCallKind : byte
        {
            None = 0,
            ZeroArg = 1,
            AllNumbers = 2,
            OneBool = 3,
            OneString = 4,
            DirectChecked = 5,
        }

        // A single declaration keeps no candidate list. Large overload
        // groups can skip impossible sizes before entering the same matcher.
        OverloadMethodWrap single;
        SignatureCalls.Invoke fastDirect;
        FastCallKind fastKind;
        int fastTop;
        int fastStart;
        ObjectCheck[] fastChecks;
        Type[] fastInputTypes;
        bool[] fastPacked;
        bool[] fastAcceptsTable;
        int fastReusable;
        ObjectTranslator fastTranslator;
        static readonly SignatureCalls.Inputs EmptyInputs = default;
        int CandidateCount => single == null ? overloads.Count : 1;
        OverloadMethodWrap Candidate(int i) => single ?? overloads[i];

        void RefreshFastDirect()
        {
            fastDirect = null;
            fastKind = FastCallKind.None;
            fastTop = -1;
            fastStart = 1;
            fastChecks = null;
            fastInputTypes = null;
            fastPacked = null;
            fastAcceptsTable = null;
            fastReusable = 0;
            fastTranslator = null;
            if (single == null || IsIndexer || defaultConstruct != null) return;
            var fn = single.DirectInvoke;
            int fixedTop = single.FixedTop;
            if (fn == null || fixedTop < 0) return;
            var checks = single.FastChecks;
            var types = single.FastInputTypes;
            int start = single.StackPosStart;
            var tr = single.OwnerTranslator;
            if (tr == null) return;
            fastDirect = fn;
            fastTop = fixedTop;
            fastStart = start;
            fastTranslator = tr;
            if (types.Length == 0)
            {
                fastKind = FastCallKind.ZeroArg;
                return;
            }
            if (single.IsNumbersOnly)
            {
                fastKind = FastCallKind.AllNumbers;
                return;
            }
            if (types.Length == 1 && types[0] == typeof(bool) &&
                checks[0].Target is ObjectCheckers && tr.UsesDefaultCodec(typeof(bool)))
            {
                fastKind = FastCallKind.OneBool;
                return;
            }
            if (types.Length == 1 && types[0] == typeof(string) &&
                checks[0].Target is ObjectCheckers && tr.UsesDefaultCodec(typeof(string)))
            {
                fastKind = FastCallKind.OneString;
                return;
            }
            if (types.Length <= 8)
            {
                fastKind = FastCallKind.DirectChecked;
                fastChecks = checks;
                fastInputTypes = types;
                fastPacked = single.FastPacked;
                fastReusable = single.ReusableCount;
                bool[] acceptsTbl = null;
                for (int i = 0; i < checks.Length; ++i)
                {
                    if (checks[i].Target is InputCheck ic && ic.AcceptsTable)
                    {
                        if (acceptsTbl == null) acceptsTbl = new bool[checks.Length];
                        acceptsTbl[i] = true;
                    }
                }
                fastAcceptsTable = acceptsTbl;
            }
            else
            {
                fastDirect = null;
            }
        }

        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.AggressiveInlining)]
        static int InvokeFastDirect(IntPtr L, SignatureCalls.Invoke fn, in SignatureCalls.Inputs values)
        {
            try
            {
                XZDiagnostics.Selected(true);
                return fn(L, in values);
            }
            catch (TargetInvocationException e)
            {
                XZDiagnostics.FailedCall();
                var inner = e.InnerException ?? e;
                return Lua.luaL_error(L, "c# exception:" + inner.Message + ",stack:" + inner.StackTrace);
            }
            catch (Exception e)
            {
                XZDiagnostics.FailedCall();
                return Lua.luaL_error(L, "c# exception:" + e.Message + ",stack:" + e.StackTrace);
            }
        }

        // Shared Mono/IL2CPP fast entry for single-overload fixed-arity direct calls:
        // 0-arg static/instance getters & methods, numeric/bool/string static & instance
        // methods, and fixed-arity typed/value-type methods (zero divergence, respects codecVersion & Hotfix).
        internal int CallFast(IntPtr L, int top)
        {
            var fn = fastDirect;
            if (fn != null && top == fastTop && !single.NeedsCodecRebind)
            {
                switch (fastKind)
                {
                    case FastCallKind.ZeroArg:
                        return InvokeFastDirect(L, fn, in EmptyInputs);
                    case FastCallKind.AllNumbers:
                    {
                        for (int i = fastStart; i <= top; ++i)
                            if (!ObjectCheckers.IsNumber(L, i)) return Call(L, top);
                        return InvokeFastDirect(L, fn, in EmptyInputs);
                    }
                    case FastCallKind.OneBool:
                        if (Lua.lua_type(L, fastStart) == LuaTypes.LUA_TBOOLEAN)
                            return InvokeFastDirect(L, fn, in EmptyInputs);
                        return Call(L, top);
                    case FastCallKind.OneString:
                    {
                        LuaTypes lt = Lua.lua_type(L, fastStart);
                        if (lt == LuaTypes.LUA_TSTRING || lt == LuaTypes.LUA_TNIL)
                            return InvokeFastDirect(L, fn, in EmptyInputs);
                        return Call(L, top);
                    }
                    case FastCallKind.DirectChecked:
                    {
                        var checks = fastChecks;
                        int start = fastStart;
                        int avail = fastReusable;
                        if (avail == 0)
                        {
                            var packed = fastPacked;
                            var types = fastInputTypes;
                            var acceptsTbl = fastAcceptsTable;
                            var tr = fastTranslator;
                            for (int i = 0; i < checks.Length; ++i)
                            {
                                int pos = start + i;
                                if (acceptsTbl != null && acceptsTbl[i])
                                {
                                    LuaTypes lt = Lua.lua_type(L, pos);
                                    if (lt == LuaTypes.LUA_TTABLE) continue;
                                    if (lt == LuaTypes.LUA_TUSERDATA && packed[i] && tr.GetTypeOf(L, pos) == types[i]) continue;
                                    if (!checks[i](L, pos)) return Call(L, top);
                                }
                                else if (!(packed[i] && tr.GetTypeOf(L, pos) == types[i]) && !checks[i](L, pos))
                                {
                                    return Call(L, top);
                                }
                            }
                            return InvokeFastDirect(L, fn, in EmptyInputs);
                        }
                        else
                        {
                            SignatureCalls.Inputs values = default;
                            var packed = fastPacked;
                            var types = fastInputTypes;
                            var acceptsTbl = fastAcceptsTable;
                            var tr = fastTranslator;
                            for (int i = 0; i < checks.Length; ++i)
                            {
                                int pos = start + i;
                                if (i < avail)
                                {
                                    if (!((InputCheck)checks[i].Target).Match(L, pos, out var value))
                                        return Call(L, top);
                                    if (value == null) avail = 0;
                                    else values.Save(pos, value);
                                }
                                else if (acceptsTbl != null && acceptsTbl[i])
                                {
                                    LuaTypes lt = Lua.lua_type(L, pos);
                                    if (lt == LuaTypes.LUA_TTABLE) continue;
                                    if (lt == LuaTypes.LUA_TUSERDATA && packed[i] && tr.GetTypeOf(L, pos) == types[i]) continue;
                                    if (!checks[i](L, pos)) return Call(L, top);
                                }
                                else if (!(packed[i] && tr.GetTypeOf(L, pos) == types[i]) && !checks[i](L, pos))
                                {
                                    return Call(L, top);
                                }
                            }
                            return InvokeFastDirect(L, fn, in values);
                        }
                    }
                }
            }
            if (overloads is Multiple group && group.Arity != null && !IsIndexer && defaultConstruct == null &&
                top >= 0 && top < group.Arity.Length)
            {
                int uniq = group.Arity[top] - 1;
                if (uniq >= 0)
                {
                    var ov = group[uniq];
                    var ofn = ov.DirectInvoke;
                    if (ofn != null && top == ov.FixedTop && !ov.NeedsCodecRebind)
                    {
                        var otypes = ov.FastInputTypes;
                        if (otypes.Length == 0)
                            return InvokeFastDirect(L, ofn, in EmptyInputs);
                        if (ov.IsNumbersOnly)
                        {
                            int ostart = ov.StackPosStart;
                            for (int i = ostart; i <= top; ++i)
                                if (!ObjectCheckers.IsNumber(L, i)) return Call(L, top);
                            return InvokeFastDirect(L, ofn, in EmptyInputs);
                        }
                    }
                }
            }
            return Call(L, top);
        }

        sealed class Multiple : System.Collections.Generic.List<OverloadMethodWrap>
        {
            // 0 = impossible, -1 = retain ranking, positive = index + 1.
            internal readonly bool Overflow;
            internal readonly sbyte[] Arity;

            internal Multiple(MethodWrap owner) : base(1 + (owner.rest?.Count ?? 0))
            {
                var cache = owner.pending;
                if (owner.first != null) Add(cache.PrepareCandidate(owner.pendingType,owner.first));
                if (owner.rest != null)
                    foreach (var member in owner.rest) Add(cache.PrepareCandidate(owner.pendingType,member));
#if !XZLUA_LINEAR_BINDING
                if (Count < 8 || Count > sbyte.MaxValue) return;
                int low = int.MaxValue, high = 0;
                for (int i=0; i<Count; ++i)
                {
                    var item = this[i];
                    int min = item.MinTop;
                    int max = item.MaxTop;
                    if (min > 63 || (max > 63 && max != int.MaxValue)) return;
                    low = Math.Min(low,min);
                    high = Math.Max(high,max);
                }
                if (low == high) return;
                Overflow = high == int.MaxValue;
                if (Overflow) high = ZLua.Emit.ParamsArrayUtil.MaxExpandArityBucket;
                var slots = new sbyte[high+1];
                for (int i=0; i<Count; ++i)
                {
                    int end = Math.Min(high,this[i].MaxTop);
                    for (int top=this[i].MinTop; top<=end; ++top)
                        slots[top] = slots[top] == 0 ? (sbyte)(i+1) : (sbyte)-1;
                }
                // A dense set of ambiguous shapes has no shortcuts to retain.
                for (int top=low; top<=high; ++top)
                    if (slots[top]>0)
                    {
                        Arity = slots;
                        XZDiagnostics.Indexed(slots.Length);
                        break;
                    }
#endif
            }
        }

        partial void OnPrepared(IntPtr state);
        partial void OnCodecsRebound();

        void PrepareGroup(IntPtr state)
        {
            if (preparing) throw new InvalidOperationException("Recursive binding of " + methodName);
            preparing = true;
            try
            {
                if (first != null && rest == null) single = pending.PrepareCandidate(pendingType,first);
                else overloads = new Multiple(this);
                // Retain the declarations until the entire group and any
                // backend capabilities are ready. Retry only preparation.
                RefreshFastDirect();
                OnPrepared(state);
                first = null;
                rest = null;
                pendingType = null;
                pending = null;
                XZDiagnostics.PreparedGroup();
            }
            catch
            {
                single = null;
                overloads = null;
                RefreshFastDirect();
                throw;
            }
            finally { preparing = false; }
        }

        internal Func<int,int,int> Scalar => CandidateCount == 1 ? Candidate(0).Scalar : null;

        OverloadMethodWrap Select(IntPtr L, int top, out SignatureCalls.Inputs values)
        {
            values = default;
            if (pending != null) PrepareGroup(L);
            if (CandidateCount > 0 && Candidate(0).NeedsCodecRebind)
            {
                for (int i = 0; i < CandidateCount; ++i) Candidate(i).RebindCodecs();
                RefreshFastDirect();
                if (IndexerSlots != null && IndexerTranslator != null)
                {
                    var checkers = IndexerTranslator.objectCheckers;
                    for (int i = 0; i < IndexerSlots.Length; ++i)
                        if (IndexerSlots[i].CandidateIndex < 0)
                            IndexerSlots[i].KeyCheck = checkers.GetChecker(IndexerSlots[i].KeyType);
                }
                OnCodecsRebound();
            }
            var selected = SelectInputs(L, top, ref values);
            if (selected != null || forceCheck || CandidateCount == 0 || IsIndexerSetter) return selected;
            values = default;
            return SelectNormalized(L, top, ref values);
        }

        // Never rewrite a valid call (including an explicit table argument).
        // Normalization runs only after ordinary selection fails, before any
        // argument conversion. All executors receive the selected input layout.
        OverloadMethodWrap SelectNormalized(IntPtr L, int top, ref SignatureCalls.Inputs values)
        {
            if (top > 0 && Candidate(0).HasClassReceiver(L))
            {
                Lua.lua_remove(L, 1);
                var exact = SelectInputs(L, --top, ref values);
                if (exact != null) return exact;
                values = default;
            }
            var selected = BestMatch(L, top, CandidateCount > 1, true, ref values);
            if (selected != null)
            {
                Lua.lua_settop(L, selected.FixedTop);
                return selected;
            }
            if (IsIndexer) return null;
            var ownerTranslator = Candidate(0).OwnerTranslator;
            if (ownerTranslator == null || ownerTranslator.luaEnv.StrictParams) return null;
            if (CandidateCount == 1)
            {
                var only = Candidate(0);
                if (only.TryMatchRelaxed(L, top, true, out int targetTop))
                {
                    if (targetTop != top) Lua.lua_settop(L, targetTop);
                    return only;
                }
                return null;
            }
            OverloadMethodWrap unique = null;
            for (int i = 0; i < CandidateCount; ++i)
            {
                var cand = Candidate(i);
                if (!cand.AcceptsArity(top)) continue;
                if (unique != null) return null;
                unique = cand;
            }
            if (unique != null && unique.TryMatchRelaxed(L, top, false, out _))
                return unique;
            return null;
        }

        OverloadMethodWrap SelectInputs(IntPtr L, int top, ref SignatureCalls.Inputs values)
        {
            if (IsIndexerSetter)
                return BestIndexerSetterMatch(L, top, (IndexerSlots != null ? IndexerSlots.Length : CandidateCount) > 1, ref values);
            if (CandidateCount == 1)
            {
                var only = Candidate(0);
                if (only.FixedTop >= 0 && only.FixedTop != top) return null;
                return only.Match(L, top, false, ref values, !forceCheck) >= 0 ? only : null;
            }
            if (overloads is Multiple group && group.Arity != null)
            {
                int slot = top < group.Arity.Length ? group.Arity[top] : (group.Overflow ? -1 : 0);
                XZDiagnostics.Bucket();
                if (slot == 0) return null;
                if (slot < 0) return BestMatch(L,top,true,false,ref values);
                var match = group[slot-1];
                return match.Match(L,top,false,ref values) >= 0 ? match : null;
            }
            // Only compare conversion costs if two shapes can consume this
            // stack. The sole remaining candidate still checks every input.
            int compatible = 0;
            for (int i = 0; i < overloads.Count && compatible < 2; ++i)
            {
                int fixedTop = overloads[i].FixedTop;
                if (fixedTop < 0 || fixedTop == top) ++compatible;
            }
            return BestMatch(L, top, compatible > 1, false, ref values);
        }

        OverloadMethodWrap BestMatch(IntPtr L, int top, bool rank, bool trailing, ref SignatureCalls.Inputs values)
        {
            if (IsIndexerSetter && !trailing)
                return BestIndexerSetterMatch(L, top, rank, ref values);
            OverloadMethodWrap.MatchRank bestRank = default;
            OverloadMethodWrap selected = null;
            SignatureCalls.Inputs matched = default;
            for (int i = 0; i < CandidateCount; ++i)
            {
                var candidate = Candidate(i);
                int inputs = top;
                if (trailing)
                {
                    if (!candidate.AcceptsTail(L, top)) continue;
                    inputs = candidate.FixedTop;
                }
                else if (candidate.FixedTop >= 0 && candidate.FixedTop != top) continue;
                int score = candidate.Match(L, inputs, rank, ref matched, out var candRank);
                if (score >= 0 && (selected == null || OverloadMethodWrap.IsBetterMatch(L, inputs, candidate, in candRank, selected, in bestRank)))
                {
                    // A better candidate can also replace a saved object with
                    // a conversion. Do not carry a value across candidates.
                    if (candidate.ReusesInputs || (selected != null && selected.ReusesInputs))
                        values = matched;
                    selected = candidate;
                    bestRank = candRank;
                    if (!trailing && (!rank || (candRank.Impossible == 0 && candRank.Lossy == 0 && candRank.InexactFloat == 0 &&
                        candRank.Coerced == 0 && candRank.Expanded == 0 && candRank.Omitted == 0 &&
                        candRank.Score == 0 && !candRank.HasNilOrNullable)))
                        break;
                }
                if (candidate.ReusesInputs) matched = default;
            }
            return selected;
        }

        static bool IsBetterIndexerKey(IntPtr L, int keyPos,
            int kImp, int kLossy, int kScore, Type keyType,
            int bestImp, int bestLossy, int bestScore, Type bestType)
        {
            if (kImp != bestImp) return kImp < bestImp;
            if (kLossy != bestLossy) return kLossy < bestLossy;
            if (keyType != null && bestType != null && keyType != bestType)
            {
                bool isNil = Lua.lua_isnil(L, keyPos);
                if (!isNil && Nullable.GetUnderlyingType(bestType) == keyType) return true;
                if (!isNil && Nullable.GetUnderlyingType(keyType) == bestType) return false;
                if (OverloadMethodWrap.IsMoreSpecificTarget(keyType, bestType)) return true;
                if (OverloadMethodWrap.IsMoreSpecificTarget(bestType, keyType)) return false;
            }
            return kScore < bestScore;
        }

        // Indexer writes must resolve to the exact same property as indexer reads:
        // rank ALL non-string indexers (including read-only ones) purely by key using
        // identical tie-breaking (declaration order), then verify the winning property
        // is writable and accepts the value. Never fall through to a different property.
        OverloadMethodWrap BestIndexerSetterMatch(IntPtr L, int top, bool rank, ref SignatureCalls.Inputs values)
        {
            int bestKeyImp = int.MaxValue, bestKeyLossy = int.MaxValue, bestKeyScore = int.MaxValue;
            Type bestKeyType = null;
            int winningCandidate = -1;
            bool hasWinner = false;
            SignatureCalls.Inputs winnerInputs = default;
            SignatureCalls.Inputs matched = default;

            if (IndexerSlots != null && IndexerSlots.Length > 0)
            {
                if (top != 3) return null;
                var tr = IndexerTranslator;
                for (int i = 0; i < IndexerSlots.Length; ++i)
                {
                    ref var slot = ref IndexerSlots[i];
                    int kImp = 0, kLossy = 0, kScore = 0;
                    Type keyType = slot.KeyType;
                    if (slot.CandidateIndex >= 0)
                    {
                        var candidate = Candidate(slot.CandidateIndex);
                        if (candidate.FixedTop >= 0 && candidate.FixedTop != top) continue;
                        if (!candidate.MatchIndexerKey(L, top, rank, ref matched, out kImp, out kLossy, out kScore))
                        {
                            if (candidate.ReusesInputs) matched = default;
                            continue;
                        }
                        if (keyType == null) keyType = candidate.IndexerKeyType;
                    }
                    else
                    {
                        if (slot.KeyCheck == null && tr != null)
                            slot.KeyCheck = tr.objectCheckers.GetChecker(slot.KeyType);
                        bool keyOk = (slot.KeyPacked && tr != null && tr.GetTypeOf(L, 2) == slot.KeyType)
                            || (slot.KeyCheck != null && slot.KeyCheck(L, 2));
                        if (!keyOk) continue;
                        kScore = rank ? OverloadMethodWrap.KeyRankCost(L, 2, slot.KeyType, tr, out kImp, out kLossy) : 0;
                        if (!rank) { kImp = 0; kLossy = 0; }
                    }

                    if (!hasWinner || IsBetterIndexerKey(L, 2, kImp, kLossy, kScore, keyType, bestKeyImp, bestKeyLossy, bestKeyScore, bestKeyType))
                    {
                        bestKeyImp = kImp;
                        bestKeyLossy = kLossy;
                        bestKeyScore = kScore;
                        bestKeyType = keyType;
                        hasWinner = true;
                        winningCandidate = slot.CandidateIndex;
                        winnerInputs = matched;
                        if (!rank || (kImp == 0 && kLossy == 0 && kScore == 0 &&
                            !Lua.lua_isnil(L, 2) && (keyType == null || Nullable.GetUnderlyingType(keyType) == null)))
                            break;
                    }
                    matched = default;
                }
                if (!hasWinner) return null;
                if (winningCandidate < 0)
                    throw new InvalidOperationException("cannot set readonly indexer on " + (IndexerOwner != null ? IndexerOwner.FullName : methodName));
                var winner = Candidate(winningCandidate);
                if (!winner.MatchIndexerValue(L, top, ref winnerInputs))
                    throw new InvalidOperationException("invalid value for indexer on " + (IndexerOwner != null ? IndexerOwner.FullName : methodName));
                if (winner.ReusesInputs) values = winnerInputs;
                return winner;
            }

            for (int i = 0; i < CandidateCount; ++i)
            {
                var candidate = Candidate(i);
                if (candidate.FixedTop >= 0 && candidate.FixedTop != top) continue;
                if (!candidate.MatchIndexerKey(L, top, rank, ref matched, out int kImp, out int kLossy, out int kScore))
                {
                    if (candidate.ReusesInputs) matched = default;
                    continue;
                }
                Type keyType = candidate.IndexerKeyType;
                if (!hasWinner || IsBetterIndexerKey(L, 2, kImp, kLossy, kScore, keyType, bestKeyImp, bestKeyLossy, bestKeyScore, bestKeyType))
                {
                    bestKeyImp = kImp;
                    bestKeyLossy = kLossy;
                    bestKeyScore = kScore;
                    bestKeyType = keyType;
                    hasWinner = true;
                    winningCandidate = i;
                    winnerInputs = matched;
                    if (!rank || (kImp == 0 && kLossy == 0 && kScore == 0 &&
                        !Lua.lua_isnil(L, 2) && (keyType == null || Nullable.GetUnderlyingType(keyType) == null)))
                        break;
                }
                if (candidate.ReusesInputs) matched = default;
            }
            if (!hasWinner || winningCandidate < 0) return null;
            var selected = Candidate(winningCandidate);
            if (!selected.MatchIndexerValue(L, top, ref winnerInputs))
                throw new InvalidOperationException("invalid value for indexer on " + (IndexerOwner != null ? IndexerOwner.FullName : methodName));
            if (selected.ReusesInputs) values = winnerInputs;
            return selected;
        }
    }

    public partial class ObjectTranslator
    {
        partial void RegisterScalar(IntPtr L, int slot, MethodWrap method);
    }
}
