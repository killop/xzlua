"""Tier-1 Managed Differential & Property-Based Automated Oracle Gate.

Replaces manual/ad-hoc edge-case hunting in the C# managed bridge with an
automated cross-path invariant verifier that runs in seconds across all 3 Win64
engines (D+, E1, E2) x NativeFastPath ON/OFF, UNITY_EDITOR CodeEmit, and
XZLUA_INLINE_VECTORS:

  1. Static Single-Source-of-Truth Architecture Lint:
     - Enum parsing unified via ObjectCasters.TryReadEnumValue
     - Script loading unified via LuaEnv.LoadBuffer (BOM stripping everywhere)
     - Parameter direction unified via MethodDescription.IsPureOut/IsOutputByRef
       and TemplateCommon IsPureOutParam/IsReadOnlyInParam/IsOutputByRefParam
     - Generated LuaWrapPusher Update<Struct> accepts plain Lua tables
     - LuaBase.GetHashCode uses 64-bit-safe IntPtr.GetHashCode + caching
     - ObjectTranslator.Update checks ReferenceEquals before RetireLayout
     - All lua_next loops copy keys before conversion (zero cursor corruption)
  2. Oracle 1 - Cross-Path Value Conversion Equivalence (V01, V03, V09, V10, V18, V20)
  3. Oracle 2 - Member Directory & Indexer Access Parity (V02, V13, V17, V19)
  4. Oracle 3 - C# Compiler Ground-Truth Differential (V04, V14, V15, V16)
  5. Oracle 4 - Lifecycle, Event & Handle Property State Machine
                (V05, V06, V07, V08, V11, V12, V21, Static Lead #2)
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import csc_matrix
import funplus_upm
import managed_runtime_torture as mrt
import patchset
from workdirs import scratch


LATE_ASM_CS = r'''
using XLua;

namespace LateExtNs
{
    public class LateFoo
    {
        public int Value = 1;
    }

    [ReflectionUse]
    public static class LateFooExtensions
    {
        public static int Ping(this LateFoo self) => self.Value;
    }
}
'''

LATE_ASM2_CS = r'''
using XLua;

namespace LateExtNs2
{
    public class LateBar
    {
        public int Value = 2;
    }

    [ReflectionUse]
    public static class LateBarExtensions
    {
        public static int Pong(this LateBar self) => self.Value;
    }
}
'''


DRIVER_CS = r'''
using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text;
using UnityEngine;
using XLua;
using LuaAPI = XLua.LuaDLL.Lua;

#if !UNITY_EDITOR
namespace XLua
{
    public sealed class XZLuaModule : SignatureCalls
    {
        protected override int Protocol => ProtocolVersion;
        protected override bool ArrayGet(Type type, IntPtr L, ObjectTranslator translator, object obj, int index) => false;
        protected override bool ArraySet(Type type, IntPtr L, ObjectTranslator translator, object obj, int arrayIdx, int objIdx) => false;
        protected override Dictionary<Type, IEnumerable<MethodInfo>> Extensions() =>
            new Dictionary<Type, IEnumerable<MethodInfo>>();
        protected override void Initialize(LuaEnv env, ObjectTranslator translator)
        {
#if XZLUA_INLINE_VECTORS
            int vec3Id = -1;
            translator.RegisterPushAndGetAndUpdate<Vector3>(
                (IntPtr L, Vector3 val) =>
                {
                    if (vec3Id == -1) vec3Id = translator.GetTypeId(L, typeof(Vector3));
                    int tag = XZInlineVecHelper.EnsureTag(translator, L, vec3Id, 3);
                    if (tag != 0 && XZInlineVecHelper.WriteVec(L, 0, tag, val.x, val.y, val.z) != 0) return;
                    IntPtr buff = LuaAPI.xlua_pushstruct(L, 12, vec3Id);
                    CopyByValue.Pack(buff, 0, val.x);
                    CopyByValue.Pack(buff, 4, val.y);
                    CopyByValue.Pack(buff, 8, val.z);
                },
                (IntPtr L, int idx, out Vector3 val) =>
                {
                    if (XZInlineVecHelper.ReadVec(L, idx, 3, out float rx, out float ry, out float rz) != 0)
                    {
                        val = new Vector3(rx, ry, rz);
                        return;
                    }
                    if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA)
                    {
                        IntPtr buff = LuaAPI.lua_touserdata(L, idx);
                        CopyByValue.UnPack(buff, 0, out float x);
                        CopyByValue.UnPack(buff, 4, out float y);
                        CopyByValue.UnPack(buff, 8, out float z);
                        val = new Vector3(x, y, z);
                        return;
                    }
                    val = default(Vector3);
                },
                (IntPtr L, int idx, Vector3 val) =>
                {
                    if (vec3Id == -1) vec3Id = translator.GetTypeId(L, typeof(Vector3));
                    int tag = XZInlineVecHelper.EnsureTag(translator, L, vec3Id, 3);
                    if (tag != 0 && XZInlineVecHelper.WriteVec(L, idx, tag, val.x, val.y, val.z) != 0) return;
                    if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA)
                    {
                        IntPtr buff = LuaAPI.lua_touserdata(L, idx);
                        CopyByValue.Pack(buff, 0, val.x);
                        CopyByValue.Pack(buff, 4, val.y);
                        CopyByValue.Pack(buff, 8, val.z);
                    }
                }
            );
#endif
        }
        sealed class OracleBridge : DelegateBridge
        {
            internal OracleBridge(int reference, LuaEnv env) : base(reference, env) {}
            public override Delegate GetDelegateByType(Type type)
            {
                if (type == typeof(Action<int>)) return new Action<int>(Action<int>);
                if (type == typeof(Action)) return new Action(Action);
                return base.GetDelegateByType(type);
            }
        }
        protected override DelegateBridge NewBridge(int reference, LuaEnv env) => new OracleBridge(reference, env);
        protected override void Find(ref Lookup q)
        {
            // Provide SignatureCalls Function<Box, int> and Function<Vector3, float> for Oracle 1 V03 differential
            if (q.Kind == Operation.Static && q.Owner == typeof(DiffOracle.V03Host) &&
                q.A == typeof(DiffOracle.V03Box) && q.B == null && q.Result == typeof(int))
            {
                q.Factory = Function<DiffOracle.V03Box, int>;
                q.Found = true;
                return;
            }
            if (q.Kind == Operation.Instance && q.Owner == typeof(DiffOracle.V03Box) &&
                q.A == typeof(DiffOracle.V03Box) && q.B == null && q.Result == typeof(int))
            {
                q.Factory = Function<DiffOracle.V03Box, int>;
                q.Found = true;
                return;
            }
            if (q.Kind == Operation.Static && q.Owner == typeof(DiffOracle.V03Host) &&
                q.A == typeof(Vector3) && q.B == null && q.Result == typeof(float))
            {
                q.Factory = Function<Vector3, float>;
                q.Found = true;
                return;
            }
        }
    }

#if XZLUA_INLINE_VECTORS
    internal static class XZInlineVecHelper
    {
        [System.Runtime.InteropServices.DllImport("xlua", CallingConvention = System.Runtime.InteropServices.CallingConvention.Cdecl)]
        internal static extern int xzlua_vector_tag(IntPtr L, int mtRef, int dims);
        [System.Runtime.InteropServices.DllImport("xlua", CallingConvention = System.Runtime.InteropServices.CallingConvention.Cdecl)]
        internal static extern int xzlua_write_vector(IntPtr L, int idx, int tag, float x, float y, float z);
        [System.Runtime.InteropServices.DllImport("xlua", CallingConvention = System.Runtime.InteropServices.CallingConvention.Cdecl)]
        internal static extern int xzlua_read_vector(IntPtr L, int idx, int dims, out float x, out float y, out float z);

        static readonly Dictionary<IntPtr, int> _tags = new Dictionary<IntPtr, int>();
        static readonly PropertyInfo _useInlineProp =
            typeof(ObjectTranslator).GetProperty("UseInlineVectors", BindingFlags.Instance | BindingFlags.NonPublic);
        internal static int EnsureTag(ObjectTranslator tr, IntPtr L, int mtRef, int dims)
        {
            if (!(bool)_useInlineProp.GetValue(tr)) return 0;
            if (!_tags.TryGetValue(L, out int tag) || tag == 0)
            {
                tag = xzlua_vector_tag(L, mtRef, dims);
                _tags[L] = tag;
            }
            return tag;
        }
        internal static int WriteVec(IntPtr L, int idx, int tag, float x, float y, float z) => xzlua_write_vector(L, idx, tag, x, y, z);
        internal static int ReadVec(IntPtr L, int idx, int dims, out float x, out float y, out float z) => xzlua_read_vector(L, idx, dims, out x, out y, out z);
    }
#endif
}
#endif

namespace DiffOracle
{
    // --- Oracle 1 types (V01, V03, V09, V10, V18, V20) ---
    [Flags] public enum FlagsLong : long { None = 0, Read = 1, High = 1L << 40 }
    [Flags] public enum FlagsULong : ulong { None = 0, Low = 1UL, Top = 1UL << 63 }
    [Flags] public enum FlagsUInt : uint { None = 0, A = 1u, High = 0x80000000u }
    [Flags] public enum FlagsShort : short { None = 0, A = 1, B = 4 }
    [Flags] public enum FlagsByte : byte { None = 0, A = 2, B = 16 }

    public static class EnumReceiver
    {
        public static long TakeLong(FlagsLong v) => (long)v;
        public static string TakeULongStr(FlagsULong v) => ((ulong)v).ToString();
        public static uint TakeUInt(FlagsUInt v) => (uint)v;
        public static long SumLongList(List<FlagsLong> xs) { long s = 0; foreach (var x in xs) s += (long)x; return s; }
        public static long SumLongDict(Dictionary<FlagsLong, FlagsLong> d) { long s = 0; foreach (var kv in d) s += (long)kv.Key + (long)kv.Value; return s; }
    }

    public class V03Box
    {
        public int Id;
        public V03Box() {}
        public V03Box(int id) { Id = id; }
        public int SelfId() => Id;
    }

    public static class V03Host
    {
        public static int ReadSig(V03Box b) => b.Id;
        public static int ReadRefl(V03Box b, int extra) => b.Id + extra;
        public static float ReadVecSig(Vector3 v) => v.x;
        public static float ReadVecRefl(Vector3 v, int extra) => v.x + extra;
        public static int TakeBoxArray(V03Box[] arr) => arr[0].Id;
        public static int TakeBoxParams(params V03Box[] arr) => arr[0].Id;
        public static float TakeVecArray(Vector3[] arr) => arr[0].x;
        public static int TakeIntArray(int[] arr) => arr[0];
        public static int TakeListDict(List<Dictionary<string, int?>> xs)
        {
            int count = 0;
            foreach (var d in xs)
                foreach (var kv in d)
                    if (kv.Key != null && kv.Value.HasValue) count += kv.Value.Value;
            return count;
        }
    }

    public class ShadowBase
    {
        public int Limit = 100;
        public int Other = 10;
        public int Keep = 50;
    }

    public class ShadowDerived : ShadowBase
    {
        public new long Limit = 200;
        public new readonly int Keep = 99;
    }

    // --- 0.2.26 Oracle types (W02, W03, W06, W10, W15, W16, W17, W22, W24, W27, Lead #2) ---
    public class W02FieldBox
    {
        public bool Flag = true;
        public static bool StaticFlag = true;
        public int Num = -1;
        public static int StaticNum = -1;
    }

    public class W03BaseIdx
    {
        public bool b;
        public bool this[double k] { get => b; set => b = value; }
    }

    public class W03DerivedIdx : W03BaseIdx
    {
        public int x;
        public int this[int k] { get => x; set => x = value; }
    }

    public static class W06NumA
    {
        public static int F(float x) => (int)x;
        public static int F(int x) => x;
    }

    public static class W06NumB
    {
        public static int F(int x) => x;
        public static int F(float x) => (int)x;
    }

    public static class W06FloatObj
    {
        public static string F(float x) => "float";
        public static string F(object x) => "object";
    }

    public enum W15Mode { Zero = 0, Alpha = 1, Beta = 2 }

    public static class W16OrderA
    {
        public static int F(params object[] xs) => xs.Length;
        public static int F(params Array[] xs) => xs.Length;
    }

    public static class W16OrderB
    {
        public static int F(params Array[] xs) => xs.Length;
        public static int F(params object[] xs) => xs.Length;
    }

    public class W17Base
    {
        private int Pick() => 1;
    }

    public class W17Derived : W17Base
    {
        private int Pick(int n) => n;
    }

    public interface IW24Grid
    {
        int this[int row, int col] { get; set; }
    }

    // Compile-time verification matching LuaInterfaceBridge.tpl.txt multi-param indexer declaration (W24)
    public sealed class W24GridCompileCheck : IW24Grid
    {
        int[,] _cells = new int[4, 4];
        int IW24Grid.this[int row, int col]
        {
            get => _cells[row, col];
            set => _cells[row, col] = value;
        }
    }

    public interface IW27Base
    {
        T Id<T>(T x);
    }

    public interface IW27Derived : IW27Base { }

    public sealed class W27Impl : IW27Derived
    {
        public T Id<T>(T x) => x;
    }

    public struct WLead2Point
    {
        public int x;
    }

    [CSharpCallLua]
    public interface IW10Box
    {
        int Run(in int x);
    }

    // --- Oracle 2 types (V02, V13, V19) ---
    public class V02PrivateReadOnly
    {
        public int b;
        private int this[int k] => 4;
        public int this[double k] { get => b; set => b = value; }
    }

    public class V02BaseWritable
    {
        public int baseB;
        public int this[double k] { get => baseB; set => baseB = value; }
    }

    public class V02DerivedPrivateOnlyRo : V02BaseWritable
    {
        private int this[int k] => 44;
    }

    public class V13Base
    {
        public int F() => 10;
        protected int F(int x) => x;
    }

    public class V13DerivedStatic : V13Base
    {
        private static int F(bool b) => b ? 99 : 0;
    }

    public class V13DerivedInst : V13Base
    {
        private int F(string s) => s.Length;
    }

    public class V19Base
    {
        public static T Id<T>(T x) => x;
    }

    public class V19Derived : V19Base
    {
        public static T Own<T>(T x) => x;
    }

    // --- Oracle 3 types (V04, V14, V15, V16 + hierarchy permutation) ---
    public static class V14OrderA
    {
        public static int F(params string[][] xs) => xs.Length;
        public static int F(params string[] xs) => xs.Length;
    }
    public static class V14OrderB
    {
        public static int F(params string[] xs) => xs.Length;
        public static int F(params string[][] xs) => xs.Length;
    }

    public class V15CtorA
    {
        public int Tag;
        public V15CtorA(in object[] xs, int flag = 0) { Tag = 1; }
        public V15CtorA(params string[] xs) { Tag = 2; }
    }
    public class V15CtorB
    {
        public int Tag;
        public V15CtorB(params string[] xs) { Tag = 2; }
        public V15CtorB(in object[] xs, int flag = 0) { Tag = 1; }
    }

    public static class V16DecA
    {
        public static string F(decimal x) => x.ToString(System.Globalization.CultureInfo.InvariantCulture);
        public static string F(object x) => "object";
    }
    public static class V16DecB
    {
        public static string F(object x) => "object";
        public static string F(decimal x) => x.ToString(System.Globalization.CultureInfo.InvariantCulture);
    }

    public interface IHier {}
    public class HBase : IHier {}
    public class HDerived : HBase {}
    public class H1 : HDerived {}
    public class H2 : H1 {}
    public class H3 : H2 {}
    public class H4 : H3 {}
    public class H5 : H4 {}
    public static class HierOrderA
    {
        public static string Pick(object x) => "object";
        public static string Pick(IHier x) => "iface";
        public static string Pick(HBase x) => "base";
        public static string Pick(HDerived x) => "derived";
    }
    public static class HierOrderB
    {
        public static string Pick(HDerived x) => "derived";
        public static string Pick(HBase x) => "base";
        public static string Pick(IHier x) => "iface";
        public static string Pick(object x) => "object";
    }

    [CSharpCallLua]
    public delegate void V04InOut(in int x, out int y);
    [CSharpCallLua]
    public delegate int V04Mixed(in int a, ref int b, out string c);

    // --- Oracle 4 types (V05, V06, V11, V12, Static Lead #2) ---
    public class V05NotifyFirstPub
    {
        private Action<int> h;
        public bool NotifyBeforeAttach = true;
        public int ListenerCount => h == null ? 0 : h.GetInvocationList().Length;
        public event Action<int> Ready
        {
            add
            {
                if (NotifyBeforeAttach)
                {
                    value?.Invoke(1);
                    h += value;
                }
                else
                {
                    h += value;
                    value?.Invoke(1);
                }
            }
            remove { h -= value; }
        }
        public static Action<int> Wrap(Action<int> a) => a;
        public static Action<int> Combine(Action<int> a, Action<int> b) => (Action<int>)Delegate.Combine(a, b);
    }

    public class V06BasePub
    {
        public virtual event Action<int> Ready;
        protected void KeepWarningAway() { Ready?.Invoke(0); }
    }

    public class V06DerivedPub : V06BasePub
    {
        private Action<int> handlers;
        public int RemoveCalls;
        public bool FailFirst = true;
        public int ListenerCount => handlers == null ? 0 : handlers.GetInvocationList().Length;
        public override event Action<int> Ready
        {
            add { handlers += value; }
            remove
            {
                RemoveCalls++;
                if (FailFirst)
                {
                    FailFirst = false;
                    throw new InvalidOperationException("transient remove failure");
                }
                handlers -= value;
            }
        }
    }

    public class V06DerivedListPub : V06BasePub
    {
        private readonly List<Action<int>> list = new List<Action<int>>();
        public int RemoveCalls;
        public bool FailFirst = true;
        public int ListenerCount => list.Count;
        public override event Action<int> Ready
        {
            add { list.Add(value); }
            remove
            {
                RemoveCalls++;
                if (FailFirst)
                {
                    FailFirst = false;
                    throw new InvalidOperationException("transient list remove failure");
                }
                list.Remove(value);
            }
        }
    }

    public class V11A
    {
        public int Ping() => 42;
    }
    public class V11B {}

    public class ReentryTarget
    {
        public int Tag = 77;
    }

    public static class Program
    {
        static void Assert(bool cond, string msg)
        {
            if (!cond) throw new Exception("ORACLE FAILURE: " + msg);
        }

        static IntPtr RawL(LuaEnv env) =>
            (IntPtr)typeof(LuaEnv).GetProperty("L", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(env);

        static ObjectTranslator TranslatorOf(LuaEnv env) =>
            (ObjectTranslator)typeof(LuaEnv).GetField("translator", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(env);

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunV12LiveCallbackReject(LuaEnv env)
        {
            var fn = env.DoString("return function(x) return x end")[0] as LuaFunction;
            Action<int> rooted = fn.Cast<Action<int>>();
            fn.Dispose();
            bool threwLive = false;
            try { env.Dispose(); }
            catch (InvalidOperationException ex) { threwLive = ex.Message.Contains("try to dispose a LuaEnv with C# callback!"); }
            Assert(threwLive, "V12 live callback failed to reject Dispose");
            GC.KeepAlive(rooted);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void BuildDeepRing(LuaEnv env, int layers)
        {
            var cb = env.DoString("return function(x) return x + 1 end")[0] as LuaFunction;
            Action<int> inner = cb.Cast<Action<int>>();
            cb.Dispose();
            object cur = new object[] { inner };
            for (int i = 0; i < layers; ++i)
            {
                var tbl = env.NewTable();
                tbl.Set("payload", cur);
                cur = new object[] { tbl };
            }
            var root = env.NewTable();
            root.Set("top", cur);
            // root and all tables/arrays become unreachable on return
            GC.KeepAlive(root);
        }

        static int Main(string[] args)
        {
            GC.KeepAlive(typeof(System.MonoType));
            string mode = args.Length > 0 ? args[0] : "default";
            bool fastPath = args.Length <= 1 || args[1] != "0";
            string lateDll = args.Length > 2 ? args[2] : "";
            string lateDll2 = args.Length > 3 ? args[3] : "";
            XZRuntimeOptions.EnableNativeFastPath = fastPath;
            int passed = 0;

            if (mode == "default")
            {
                // W18: Touch SignatureCalls.ActiveId (installs non-null generated extensionMethodMap)
                // BEFORE loading lateDll and BEFORE any LuaEnv / GetExtensionMethodsOf query!
                _ = SignatureCalls.ActiveId;
                if (!string.IsNullOrEmpty(lateDll))
                    Assembly.LoadFrom(lateDll);

                RunOracle1_ValueConversion(); passed++;
                RunOracle2_MembersAndIndexers(lateDll, lateDll2); passed++;
                RunOracle3_OverloadDifferential(); passed++;
                RunOracle4_LifecycleEventsAndHandles(); passed++;
            }
            else if (mode == "editor_v04")
            {
                RunOracle3_CodeEmitV04(); passed++;
            }
            else if (mode == "inline_v07")
            {
                RunOracle4_InlineVectorV07(); passed++;
            }
            else if (mode == "no_ts_w15")
            {
                RunOracle_W15GetKeys(); passed++;
            }
            else
            {
                throw new ArgumentException("Unknown mode: " + mode);
            }

            Console.WriteLine("ORACLE_PASS=" + passed);
            return 0;
        }

        static void RunOracle1_ValueConversion()
        {
            using (var env = new LuaEnv())
            {
                // V01: 64-bit & unsigned enum cross-path equivalence
                long expectedLong = (long)(FlagsLong.Read | FlagsLong.High); // 1099511627777
                ulong expectedULong = (ulong)(FlagsULong.Low | FlagsULong.Top);
                uint expectedUInt = (uint)(FlagsUInt.A | FlagsUInt.High);

                env.Global.Set("ELong", typeof(FlagsLong));
                env.Global.Set("EULong", typeof(FlagsULong));
                env.Global.Set("EUInt", typeof(FlagsUInt));
                env.Global.Set("ERecv", typeof(EnumReceiver));

                var r1 = env.DoString(@"
                    local a = CS.DiffOracle.FlagsLong.__CastFrom(1099511627777)
                    local b = CS.DiffOracle.FlagsLong.__CastFrom('Read, High')
                    local ra = CS.DiffOracle.EnumReceiver.TakeLong(a)
                    local rb = CS.DiffOracle.EnumReceiver.TakeLong(b)
                    local rl = CS.DiffOracle.EnumReceiver.SumLongList({1099511627777, a, b})
                    local rd = CS.DiffOracle.EnumReceiver.SumLongDict({[1099511627777] = a})
                    local u1 = CS.DiffOracle.FlagsUInt.__CastFrom(2147483649)
                    local u2 = CS.DiffOracle.FlagsUInt.__CastFrom('A, High')
                    local ru1 = CS.DiffOracle.EnumReceiver.TakeUInt(u1)
                    local ru2 = CS.DiffOracle.EnumReceiver.TakeUInt(u2)
                    local ul1 = CS.DiffOracle.FlagsULong.__CastFrom(uint64.parse('9223372036854775809'))
                    local ul2 = CS.DiffOracle.FlagsULong.__CastFrom('Low, Top')
                    local rul1 = CS.DiffOracle.EnumReceiver.TakeULongStr(ul1)
                    local rul2 = CS.DiffOracle.EnumReceiver.TakeULongStr(ul2)
                    return ra, rb, rl, rd, ru1, ru2, rul1, rul2
                ");
                Assert(Convert.ToInt64(r1[0]) == expectedLong, "V01 __CastFrom(num) long mismatch: " + r1[0]);
                Assert(Convert.ToInt64(r1[1]) == expectedLong, "V01 __CastFrom(str) long mismatch");
                Assert(Convert.ToInt64(r1[2]) == expectedLong * 3, "V01 List<FlagsLong> mismatch");
                Assert(Convert.ToInt64(r1[3]) == expectedLong * 2, "V01 Dict<FlagsLong> mismatch");
                Assert(Convert.ToUInt32(r1[4]) == expectedUInt && Convert.ToUInt32(r1[5]) == expectedUInt, "V01 uint enum mismatch");
                Assert((string)r1[6] == expectedULong.ToString() && (string)r1[7] == expectedULong.ToString(),
                    "V01 ulong enum mismatch: " + r1[6] + " vs " + r1[7]);
                env.Global.Set("enumNum", expectedLong);
                Assert((long)env.Global.Get<FlagsLong>("enumNum") == expectedLong, "V01 Global.Get<FlagsLong> mismatch");

                // W09: ulong enum bitwise & and | with bit 63 (1UL << 63) must NOT throw OverflowException
                var w09 = env.DoString(@"
                    local hi = CS.DiffOracle.FlagsULong.Top
                    local lo = CS.DiffOracle.FlagsULong.Low
                    local bor = hi | lo
                    local band = hi & hi
                    local bandLo = bor & lo
                    return CS.DiffOracle.EnumReceiver.TakeULongStr(bor),
                           CS.DiffOracle.EnumReceiver.TakeULongStr(band),
                           CS.DiffOracle.EnumReceiver.TakeULongStr(bandLo)
                ");
                Assert((string)w09[0] == ((ulong)(FlagsULong.Top | FlagsULong.Low)).ToString(), "W09 ulong enum | mismatch: " + w09[0]);
                Assert((string)w09[1] == ((ulong)FlagsULong.Top).ToString(), "W09 ulong enum & mismatch: " + w09[1]);
                Assert((string)w09[2] == ((ulong)FlagsULong.Low).ToString(), "W09 ulong enum bor&lo mismatch: " + w09[2]);

                // V03: Custom caster cross-path equivalence (both post-warmup and pre-warmup!)
                // First warm up ReadSig (SignatureCalls), ReadRefl (Reflection), ReadVecSig, arrays
                var origBox = new V03Box(1);
                var boxArr = new[] { new V03Box(1), new V03Box(2) };
                var vecArr = new[] { new Vector3(1, 2, 3), new Vector3(4, 5, 6) };
                var intArr = new[] { 10, 20 };
                env.Global.Set("origBox", origBox);
                env.Global.Set("boxArr", boxArr);
                env.Global.Set("vecArr", vecArr);
                env.Global.Set("intArr", intArr);
                env.Global.Set("origVec", new Vector3(1, 2, 3));

                var pre = env.DoString(@"
                    return CS.DiffOracle.V03Host.ReadSig(origBox),
                           CS.DiffOracle.V03Host.ReadRefl(origBox, 0),
                           CS.DiffOracle.V03Host.ReadVecSig(origVec),
                           origBox:SelfId()
                ");
                Assert(Convert.ToInt32(pre[0]) == 1 && Convert.ToInt32(pre[1]) == 1 && Convert.ToSingle(pre[2]) == 1f && Convert.ToInt32(pre[3]) == 1,
                    "V03 warmup baseline failed");

                // Now register custom casters AFTER warmup (including reentrant GetObject inside Box caster!)
                var tr = TranslatorOf(env);
                tr.RegisterCaster<V03Box>((IntPtr L, int idx, out V03Box val) =>
                {
                    // Reentrant self-read must NOT stack-overflow and must read original object
                    var raw = tr.GetObject(L, idx, typeof(V03Box)) as V03Box;
                    val = new V03Box(raw != null ? raw.Id + 41 : 42);
                });
                tr.RegisterCaster<Vector3>((IntPtr L, int idx, out Vector3 val) =>
                {
                    val = new Vector3(42f, 42f, 42f);
                });
                tr.RegisterCaster<int>((IntPtr L, int idx, out int val) =>
                {
                    val = LuaAPI.xlua_tointeger(L, idx) + 100;
                });

                var post = env.DoString(@"
                    local rSig = CS.DiffOracle.V03Host.ReadSig(origBox)
                    local rRefl = CS.DiffOracle.V03Host.ReadRefl(origBox, 0) -- extra=0 becomes 100 via int caster
                    boxArr[1] = boxArr[0]
                    local rArrSet = boxArr[1].Id
                    local rTblArr = CS.DiffOracle.V03Host.TakeBoxArray({ boxArr[0] })
                    local rRecv = origBox:SelfId() -- receiver must stay original (1), NOT 42!
                    local rVecSig = CS.DiffOracle.V03Host.ReadVecSig(origVec)
                    vecArr[1] = vecArr[0]
                    local rVecArrSet = vecArr[1].x
                    local rVecTbl = CS.DiffOracle.V03Host.TakeVecArray({ vecArr[0] })
                    local rVecEmptyTbl = CS.DiffOracle.V03Host.TakeVecArray({ {} })
                    intArr[1] = 5
                    local rIntArrSet = intArr[1]
                    return rSig, rRefl, rArrSet, rTblArr, rRecv, rVecSig, rVecArrSet, rVecTbl, rVecEmptyTbl, rIntArrSet
                ");
                Assert(Convert.ToInt32(post[0]) == 42, "V03 SignatureCalls Box mismatch: " + post[0]);
                Assert(Convert.ToInt32(post[1]) == 142, "V03 Reflection Box+int mismatch: " + post[1]);
                Assert(Convert.ToInt32(post[2]) == 42, "V03 ArrayNewIndexer Box mismatch: " + post[2]);
                Assert(Convert.ToInt32(post[3]) == 42, "V03 Table->Box[] mismatch: " + post[3]);
                Assert(Convert.ToInt32(post[4]) == 1, "V03 Receiver Box was wrongly transformed: " + post[4]);
                Assert(Convert.ToSingle(post[5]) == 42f, "V03 SignatureCalls Vector3 mismatch: " + post[5]);
                Assert(Convert.ToSingle(post[6]) == 42f, "V03 ArrayNewIndexer Vector3 mismatch: " + post[6]);
                Assert(Convert.ToSingle(post[7]) == 42f, "V03 Table->Vector3[] mismatch: " + post[7]);
                Assert(Convert.ToSingle(post[8]) == 42f, "V03 EmptyTable->Vector3[] mismatch: " + post[8]);
                Assert(Convert.ToInt32(post[9]) == 105, "V03 ArrayNewIndexer primitive int custom caster bypassed: " + post[9]);
                Assert(env.Global.Get<V03Box>("origBox").Id == 42, "V03 Global.Get<V03Box> mismatch");
                Assert(env.Global.Get<Vector3>("origVec").x == 42f, "V03 Global.Get<Vector3> mismatch");

                // W01: LuaTable fast native reads (int/long/double) & LuaFunction.Func<int,int,int> must obey RegisterCaster
                tr.RegisterCaster<long>((IntPtr L, int idx, out long val) => { val = 99L; });
                tr.RegisterCaster<double>((IntPtr L, int idx, out double val) => { val = 99.5; });
                var w01Tbl = env.DoString("return { x = 1 }")[0] as LuaTable;
                var w01Meta = env.DoString("return setmetatable({}, { __index = function() return 1 end })")[0] as LuaTable;
                w01Tbl.Get("x", out int w01OutI);
                w01Tbl.Get("x", out long w01OutL);
                w01Tbl.Get("x", out double w01OutD);
                Assert(w01Tbl.Get<int>("x") == 101 && w01OutI == 101 && w01Tbl.GetInPath<int>("x") == 101 && w01Meta.Get<int>("x") == 101,
                    $"W01 int custom caster bypassed: Get={w01Tbl.Get<int>("x")} Out={w01OutI} Path={w01Tbl.GetInPath<int>("x")}");
                Assert(w01Tbl.Get<long>("x") == 99L && w01OutL == 99L && w01Tbl.GetInPath<long>("x") == 99L && w01Meta.Get<long>("x") == 99L,
                    $"W01 long custom caster bypassed: Get={w01Tbl.Get<long>("x")} Out={w01OutL}");
                Assert(w01Tbl.Get<double>("x") == 99.5 && w01OutD == 99.5 && w01Tbl.GetInPath<double>("x") == 99.5 && w01Meta.Get<double>("x") == 99.5,
                    $"W01 double custom caster bypassed: Get={w01Tbl.Get<double>("x")} Out={w01OutD}");
                var w01Fn = env.DoString("return function(a, b) return a + b end")[0] as LuaFunction;
                int w01FnRet = w01Fn.Func<int, int, int>(2, 3);
                Assert(w01FnRet == 105, "W01 LuaFunction.Func<int,int,int> bypassed RegisterCaster<int>: got " + w01FnRet);
                w01Fn.Dispose();
                w01Tbl.Dispose();
                w01Meta.Dispose();

                // W05: Direct params array argument must obey RegisterCaster<V03Box[]>
                tr.RegisterCaster<V03Box[]>((IntPtr L, int idx, out V03Box[] val) => { val = new[] { new V03Box(4242) }; });
                var w05 = env.DoString(@"
                    return CS.DiffOracle.V03Host.TakeBoxArray(boxArr),
                           CS.DiffOracle.V03Host.TakeBoxParams(boxArr),
                           CS.DiffOracle.V03Host.TakeBoxParams(origBox, origBox)
                ");
                Assert(Convert.ToInt32(w05[0]) == 4242 && Convert.ToInt32(w05[1]) == 4242,
                    $"W05 direct params array bypassed RegisterCaster<V03Box[]>: normal={w05[0]} params={w05[1]}");
                Assert(Convert.ToInt32(w05[2]) == 42, "W05 expanded params element caster mismatch: " + w05[2]);
            }

            // Fresh env for W02, W15, Lead #2, V09, V10, V18, V20 (clean default int caster)
            using (var env = new LuaEnv())
            {
                // W02: Boxed (object)false / (object)42 userdata written to instance & static primitive fields
                var tr = TranslatorOf(env);
                var rawL = RawL(env);
                tr.Push(rawL, (object)false);
                LuaAPI.xlua_setglobal(rawL, "boxedFalse");
                tr.Push(rawL, (object)42);
                LuaAPI.xlua_setglobal(rawL, "boxedInt");
                var w02Box = new W02FieldBox();
                W02FieldBox.StaticFlag = true;
                W02FieldBox.StaticNum = -1;
                env.Global.Set("w02Box", w02Box);
                env.DoString(@"
                    assert(type(boxedFalse) == 'userdata', 'W02 setup boxedFalse not userdata')
                    w02Box.Flag = boxedFalse
                    CS.DiffOracle.W02FieldBox.StaticFlag = boxedFalse
                    w02Box.Num = boxedInt
                    CS.DiffOracle.W02FieldBox.StaticNum = boxedInt
                ");
                Assert(!w02Box.Flag && !W02FieldBox.StaticFlag,
                    $"W02 boxed false field mismatch: inst={w02Box.Flag} static={W02FieldBox.StaticFlag}");
                Assert(w02Box.Num == 42 && W02FieldBox.StaticNum == 42,
                    $"W02 boxed int field mismatch: inst={w02Box.Num} static={W02FieldBox.StaticNum}");
                // Normal Lua boolean & int writes still work
                env.DoString("w02Box.Flag = true; w02Box.Flag = false; w02Box.Num = 77");
                Assert(!w02Box.Flag && w02Box.Num == 77, "W02 normal primitive write regressed");

                // W15: LuaTable.ForEach<W15Mode, int> parity with Dictionary<W15Mode, int> on string/numeric/mixed keys
                foreach (var expr in new[] { "return { Alpha = 7 }", "return { [1] = 7 }", "return { Alpha = 7, unrelated = 9 }" })
                {
                    var t15 = env.DoString(expr)[0] as LuaTable;
                    int cnt = 0;
                    W15Mode gotKey = W15Mode.Zero;
                    int gotVal = 0;
                    t15.ForEach<W15Mode, int>((k, v) => { cnt++; gotKey = k; gotVal = v; });
                    Assert(cnt == 1 && gotKey == W15Mode.Alpha && gotVal == 7,
                        $"W15 ForEach<W15Mode,int> failed on '{expr}': cnt={cnt} key={gotKey} val={gotVal}");
                    t15.Dispose();
                }

                // Lead #2: ObjectTranslator.Update on plain Lua table for non-GCOptimize struct must be no-op (not throw)
                int topL2 = LuaAPI.lua_gettop(rawL);
                env.DoString("wLead2Tbl = { x = 1 }; wLead2Num = 123");
                LuaAPI.xlua_getglobal(rawL, "wLead2Tbl");
                tr.Update(rawL, -1, new WLead2Point { x = 2 }); // Must NOT throw!
                LuaAPI.lua_pop(rawL, 1);
                LuaAPI.xlua_getglobal(rawL, "wLead2Num");
                bool threwOnNum = false;
                try { tr.Update(rawL, -1, new WLead2Point { x = 2 }); }
                catch (Exception ex) { threwOnNum = ex.Message.Contains("can not update"); }
                LuaAPI.lua_pop(rawL, 1);
                Assert(threwOnNum, "Lead #2 Update on non-table/non-userdata did not throw!");
                Assert(LuaAPI.lua_gettop(rawL) == topL2, "Lead #2 leaked Lua stack");
            }

            // Fresh env for V09, V10, V18, V20 (clean default int caster)
            using (var env = new LuaEnv())
            {
                // V09: Typed return value assignability in LuaFunction.Call
                var plainObj = new object();
                env.Global.Set("o", plainObj);
                var fBad = env.DoString("return function() return o, true end")[0] as LuaFunction;
                int topBefore = LuaAPI.lua_gettop(RawL(env));
                bool threwV09 = false;
                try
                {
                    fBad.Call(Array.Empty<object>(), new[] { typeof(LuaTable), typeof(bool) });
                }
                catch (InvalidCastException ex)
                {
                    threwV09 = ex.Message.Contains("#1") && ex.Message.Contains("LuaTable");
                }
                Assert(threwV09, "V09 LuaFunction.Call did not reject System.Object for LuaTable return!");
                Assert(LuaAPI.lua_gettop(RawL(env)) == topBefore, "V09 leaked Lua stack after InvalidCastException!");
                // Untyped Call() must keep returning raw object
                var rawRet = fBad.Call();
                Assert(ReferenceEquals(rawRet[0], plainObj) && (bool)rawRet[1], "V09 untyped Call regressed");
                fBad.Dispose();

                // nil for non-nullable value type must throw; nil for Nullable<int> must succeed
                var fNil = env.DoString("return function() return nil, 5 end")[0] as LuaFunction;
                bool threwNilStruct = false;
                try { fNil.Call(Array.Empty<object>(), new[] { typeof(Vector3), typeof(int) }); }
                catch (InvalidCastException) { threwNilStruct = true; }
                Assert(threwNilStruct, "V09 nil->Vector3 did not throw InvalidCastException");
                var okNullable = fNil.Call(Array.Empty<object>(), new[] { typeof(int?), typeof(int) });
                Assert(okNullable[0] == null && Convert.ToInt32(okNullable[1]) == 5, "V09 nil->int? failed");
                fNil.Dispose();

                // V10: Mutating custom string key caster (calling lua_tostring) across ALL 4 lua_next loops
                var tr = TranslatorOf(env);
                tr.RegisterCaster<string>((IntPtr L, int i, out string s) => { s = LuaAPI.lua_tostring(L, i); });
                var d1 = env.DoString("return CS.DiffOracle.V03Host.TakeListDict({{a=7}})")[0];
                var d2 = env.DoString("return CS.DiffOracle.V03Host.TakeListDict({{[1]=7, [2]=8, b=9}})")[0];
                Assert(Convert.ToInt32(d1) == 7 && Convert.ToInt32(d2) == 24, "V10 IDictionary lua_next cursor corrupted: " + d1 + "," + d2);

                var tbl = env.DoString("return {[1]=10, [2]=20, k=30}")[0] as LuaTable;
                int sumForEach = 0;
                int countForEach = 0;
                tbl.ForEach<string, int>((k, v) => { sumForEach += v; countForEach++; });
                Assert(countForEach == 3 && sumForEach == 60, "V10 LuaTable.ForEach lua_next cursor corrupted: " + countForEach + "," + sumForEach);
                MethodInfo getKeysGen = null, getKeysObj = null;
                foreach (var mi in typeof(LuaTable).GetMethods(BindingFlags.Public | BindingFlags.Instance))
                {
                    if (mi.Name != "GetKeys") continue;
                    if (mi.IsGenericMethodDefinition) getKeysGen = mi.MakeGenericMethod(typeof(string));
                    else if (mi.GetParameters().Length == 0) getKeysObj = mi;
                }
                var keysTyped = new List<string>((IEnumerable<string>)getKeysGen.Invoke(tbl, null));
                Assert(keysTyped.Count == 3, "V10 LuaTable.GetKeys<string> cursor corrupted: " + keysTyped.Count);
                int objKeyCount = 0;
                foreach (var _ in (System.Collections.IEnumerable)getKeysObj.Invoke(tbl, null)) objKeyCount++;
                Assert(objKeyCount == 3, "V10 LuaTable.GetKeys() cursor corrupted: " + objKeyCount);
                tbl.Dispose();

                // V18: Most-derived field shadowing in table-to-object caster (including readonly hiding)
                env.DoString("v18 = { Limit = 7, Other = 8, Keep = 123 }");
                var sd = env.Global.Get<ShadowDerived>("v18");
                ShadowBase sb = sd;
                Assert(sd.Limit == 7L, "V18 derived Limit != 7");
                Assert(sb.Limit == 100, "V18 base shadowed Limit was clobbered to " + sb.Limit);
                Assert(sb.Other == 8, "V18 inherited non-shadowed Other != 8");
                Assert(sd.Keep == 99 && sb.Keep == 50, "V18 readonly-shadowed base Keep was clobbered to " + sb.Keep);

                // V20: UTF-8 BOM & binary bytecode parity across DoString, LoadString, and AddLoader
                byte[] bomScript = Encoding.UTF8.GetBytes("\uFEFFreturn 42");
                var dsBom = env.DoString(bomScript, "@v20_ds");
                Assert(Convert.ToInt32(dsBom[0]) == 42, "V20 DoString(BOM) failed");
                var fnBom = env.LoadString<LuaFunction>(bomScript, "@v20_ls");
                Assert(Convert.ToInt32(fnBom.Call()[0]) == 42, "V20 LoadString(BOM) failed");
                fnBom.Dispose();
                env.AddLoader((ref string fp) => fp == "v20mod" ? bomScript : null);
                var reqBom = env.DoString("return require('v20mod')");
                Assert(Convert.ToInt32(reqBom[0]) == 42, "V20 require(BOM) failed");

                // Chunk name preservation on error + binary bytecode preservation
                byte[] bomErr = Encoding.UTF8.GetBytes("\uFEFFerror('boom')");
                bool preservedName = false;
                try { env.DoString(bomErr, "@my_bom_chunk.lua"); }
                catch (LuaException ex) { preservedName = ex.Message.Contains("my_bom_chunk.lua"); }
                Assert(preservedName, "V20 chunk name lost after BOM strip");

                env.DoString("_v20_bc = string.dump(function() return 777 end)");
                byte[] bytecode = env.Global.Get<byte[]>("_v20_bc");
                Assert(bytecode != null && bytecode.Length > 4 && bytecode[0] == 0x1B, "V20 bytecode header invalid");
                Assert(Convert.ToInt32(env.DoString(bytecode, "@bc")[0]) == 777, "V20 binary bytecode DoString failed");
            }
        }

        static void RunOracle2_MembersAndIndexers(string lateDll, string lateDll2)
        {
            using (var env = new LuaEnv())
            {
                // V02: Private readonly indexer after private_accessible (same class AND derived over writable base)
                var p = new V02PrivateReadOnly();
                var d = new V02DerivedPrivateOnlyRo();
                env.Global.Set("p", p);
                env.Global.Set("d", d);
                var r = env.DoString(@"
                    local preRead = p[1]
                    p[1] = 5
                    local afterPreWrite = p.b
                    xlua.private_accessible(CS.DiffOracle.V02PrivateReadOnly)
                    local postRead = p[1]
                    local okRo = pcall(function() p[1] = 7 end)
                    local afterRoB = p.b
                    p[1.5] = 11
                    local afterDoubleB = p.b

                    d[1] = 3
                    local baseBefore = d.baseB
                    xlua.private_accessible(CS.DiffOracle.V02DerivedPrivateOnlyRo)
                    local dRead = d[1]
                    local okDerRo = pcall(function() d[1] = 88 end)
                    local baseAfter = d.baseB
                    return preRead, afterPreWrite, postRead, okRo, afterRoB, afterDoubleB, baseBefore, dRead, okDerRo, baseAfter
                ");
                Assert(Convert.ToInt32(r[0]) == 0 && Convert.ToInt32(r[1]) == 5, "V02 pre-private_accessible baseline failed");
                Assert(Convert.ToInt32(r[2]) == 4, "V02 private readonly getter != 4");
                Assert(!(bool)r[3], "V02 writing private readonly indexer succeeded!");
                Assert(Convert.ToInt32(r[4]) == 5, "V02 writing private readonly indexer mutated public b to " + r[4]);
                Assert(Convert.ToInt32(r[5]) == 11, "V02 writing double indexer failed");
                Assert(Convert.ToInt32(r[6]) == 3 && Convert.ToInt32(r[7]) == 44, "V02 derived baseline failed");
                Assert(!(bool)r[8] && Convert.ToInt32(r[9]) == 3, "V02 derived-only private readonly indexer fell through to base!");

                // V13: Private static method on derived must NOT hide base instance overloads;
                // AND private instance method on derived must retain base protected/public overloads.
                env.Global.Set("dStatic", new V13DerivedStatic());
                env.Global.Set("dInst", new V13DerivedInst());
                var r13 = env.DoString(@"
                    xlua.private_accessible(CS.DiffOracle.V13Base)
                    local a1 = dStatic:F(1)
                    xlua.private_accessible(CS.DiffOracle.V13DerivedStatic)
                    local a2 = dStatic:F(1)
                    local a3 = dStatic:F()
                    local a4 = CS.DiffOracle.V13DerivedStatic.F(true)

                    xlua.private_accessible(CS.DiffOracle.V13DerivedInst)
                    local b1 = dInst:F('hello')
                    local b2 = dInst:F(7)
                    local b3 = dInst:F()
                    return a1, a2, a3, a4, b1, b2, b3
                ");
                Assert(Convert.ToInt32(r13[0]) == 1 && Convert.ToInt32(r13[1]) == 1 &&
                       Convert.ToInt32(r13[2]) == 10 && Convert.ToInt32(r13[3]) == 99,
                       "V13 derived static private hid base instance overload!");
                Assert(Convert.ToInt32(r13[4]) == 5 && Convert.ToInt32(r13[5]) == 7 && Convert.ToInt32(r13[6]) == 10,
                       "V13 derived instance private lost base protected/public overload!");

                // V19: Inherited public static generic method via xlua.get_generic_method
                var r19 = env.DoString(@"
                    local gb = xlua.get_generic_method(CS.DiffOracle.V19Base, 'Id')
                    local gd = xlua.get_generic_method(CS.DiffOracle.V19Derived, 'Id')
                    local go = xlua.get_generic_method(CS.DiffOracle.V19Derived, 'Own')
                    assert(gb ~= nil, 'V19 base Id nil')
                    assert(gd ~= nil, 'V19 derived inherited static Id nil')
                    assert(go ~= nil, 'V19 derived Own nil')
                    return gb(CS.System.Int32)(123), gd(CS.System.Int32)(456), go(CS.System.String)('ok')
                ");
                Assert(Convert.ToInt32(r19[0]) == 123 && Convert.ToInt32(r19[1]) == 456 && (string)r19[2] == "ok",
                    "V19 get_generic_method inherited static generic mismatch");

                // W03: Derived indexer key matched + wrong value type MUST throw and NOT fall through to base indexer!
                var w03 = new W03DerivedIdx();
                env.Global.Set("w03d", w03);
                var r03 = env.DoString(@"
                    local okBad = pcall(function() w03d[1] = true end)
                    local afterBadX = w03d[1]
                    local afterBadB = w03d.b
                    w03d[1] = 17
                    local afterGoodX = w03d[1]
                    return okBad, afterBadX, afterBadB, afterGoodX
                ");
                Assert(!(bool)r03[0], "W03 derived indexer accepted invalid bool value without error!");
                Assert(Convert.ToInt32(r03[1]) == 0 && !(bool)r03[2],
                    $"W03 derived indexer value mismatch fell through to base: x={r03[1]} b={r03[2]}");
                Assert(Convert.ToInt32(r03[3]) == 17 && !w03.b, "W03 valid derived indexer write failed");

                // W17: xlua.private_accessible(Derived) after Derived is instantiated must expose base private overloads too!
                var r17 = env.DoString(@"
                    local d = CS.DiffOracle.W17Derived()
                    xlua.private_accessible(CS.DiffOracle.W17Derived)
                    return d:Pick(), d:Pick(2)
                ");
                Assert(Convert.ToInt32(r17[0]) == 1 && Convert.ToInt32(r17[1]) == 2,
                    $"W17 private_accessible(Derived) lost base private overload: ({r17[0]}, {r17[1]})");

                // W27: xlua.get_generic_method on sub-interface finds parent interface generic instance method
                env.Global.Set("w27Impl", (IW27Derived)new W27Impl());
                var r27 = env.DoString(@"
                    local gb = xlua.get_generic_method(CS.DiffOracle.IW27Base, 'Id')
                    local gd = xlua.get_generic_method(CS.DiffOracle.IW27Derived, 'Id')
                    assert(gb ~= nil, 'W27 base interface Id nil')
                    assert(gd ~= nil, 'W27 derived interface inherited Id nil')
                    return gb(CS.System.Int32)(w27Impl, 77), gd(CS.System.Int32)(w27Impl, 88)
                ");
                Assert(Convert.ToInt32(r27[0]) == 77 && Convert.ToInt32(r27[1]) == 88,
                    $"W27 interface get_generic_method failed: ({r27[0]}, {r27[1]})");

                // W23: Non-TextAsset returned from Resources.Load must not crash LoadFromResource or block later searchers
                UnityEngine.Resources.OnLoad = p => p == "w23_non_text.lua" ? new UnityEngine.Object() : null;
                try
                {
                    var r23 = env.DoString(@"
                        table.insert(package.searchers, function(name)
                            if name == 'w23_non_text' then
                                return function() return 42 end
                            end
                        end)
                        return require('w23_non_text')
                    ");
                    Assert(Convert.ToInt32(r23[0]) == 42, "W23 non-TextAsset blocked fallback searcher: " + r23[0]);
                }
                finally
                {
                    UnityEngine.Resources.OnLoad = null;
                }

                // W24: Verify multi-param explicit interface indexer compiles & works
                IW24Grid grid = new W24GridCompileCheck();
                grid[1, 2] = 55;
                Assert(grid[1, 2] == 55, "W24 grid sanity check failed");
            }

            // W18: LateExtAsm was loaded AFTER SignatureCalls.ActiveId installed non-null Extensions()
            // and BEFORE any GetExtensionMethodsOf query — Ping() MUST still be visible!
            if (!string.IsNullOrEmpty(lateDll))
            {
                using (var envW18 = new LuaEnv())
                {
                    var rw18 = envW18.DoString("local foo = CS.LateExtNs.LateFoo(); return foo:Ping()");
                    Assert(Convert.ToInt32(rw18[0]) == 1, "W18 post-module pre-query late extension Ping() failed: " + rw18[0]);
                }
            }

            // V17: Second late DLL loaded AFTER envW18 already ran GetExtensionMethodsOf must also be visible
            if (!string.IsNullOrEmpty(lateDll2))
            {
                Assembly.LoadFrom(lateDll2);
                using (var envB = new LuaEnv())
                {
                    var rv17 = envB.DoString("local bar = CS.LateExtNs2.LateBar(); return bar:Pong()");
                    Assert(Convert.ToInt32(rv17[0]) == 2, "V17 post-query late extension Pong() failed: " + rv17[0]);
                }
            }
        }

        static void RunOracle3_OverloadDifferential()
        {
            using (var env = new LuaEnv())
            {
                var arr = new[] { "a", "b" };
                // C# compiler ground truth
                int csV14A = V14OrderA.F(arr);
                int csV14B = V14OrderB.F(arr);
                int csV15A = new V15CtorA(arr).Tag;
                int csV15B = new V15CtorB(arr).Tag;
                string csHierA = HierOrderA.Pick(new HDerived());
                string csHierB = HierOrderB.Pick(new HDerived());
                string csH5A = HierOrderA.Pick(new H5());
                string csH5B = HierOrderB.Pick(new H5());
                int csW16A = W16OrderA.F(arr);
                int csW16B = W16OrderB.F(arr);

                env.Global.Set("arr", arr);
                env.Global.Set("hd", new HDerived());
                env.Global.Set("h5", new H5());
                var r = env.DoString(@"
                    local v14a = CS.DiffOracle.V14OrderA.F(arr)
                    local v14b = CS.DiffOracle.V14OrderB.F(arr)
                    local v15a = CS.DiffOracle.V15CtorA(arr).Tag
                    local v15b = CS.DiffOracle.V15CtorB(arr).Tag
                    local v16a_small = CS.DiffOracle.V16DecA.F(1e-10)
                    local v16a_tiny  = CS.DiffOracle.V16DecA.F(1e-100)
                    local v16b_small = CS.DiffOracle.V16DecB.F(1e-10)
                    local v16b_tiny  = CS.DiffOracle.V16DecB.F(1e-100)
                    local ha = CS.DiffOracle.HierOrderA.Pick(hd)
                    local hb = CS.DiffOracle.HierOrderB.Pick(hd)
                    local h5a = CS.DiffOracle.HierOrderA.Pick(h5)
                    local h5b = CS.DiffOracle.HierOrderB.Pick(h5)
                    local w16a = CS.DiffOracle.W16OrderA.F(arr)
                    local w16b = CS.DiffOracle.W16OrderB.F(arr)
                    local w06a_flt = CS.DiffOracle.W06NumA.F(16777217.0)
                    local w06b_flt = CS.DiffOracle.W06NumB.F(16777217.0)
                    local w06a_int = CS.DiffOracle.W06NumA.F(16777217)
                    local w06a_lo  = CS.DiffOracle.W06NumA.F(16777216.0)
                    local w06a_hi  = CS.DiffOracle.W06NumA.F(16777218.0)
                    local w06_dec  = CS.DiffOracle.W06FloatObj.F(0.1)
                    local w06_ovf  = CS.DiffOracle.W06FloatObj.F(1e300)
                    return v14a, v14b, v15a, v15b, v16a_small, v16a_tiny, v16b_small, v16b_tiny, ha, hb,
                           h5a, h5b, w16a, w16b, w06a_flt, w06b_flt, w06a_int, w06a_lo, w06a_hi, w06_dec, w06_ovf
                ");
                Assert(Convert.ToInt32(r[0]) == csV14A && Convert.ToInt32(r[1]) == csV14B && csV14A == 2,
                    "V14 params normal-vs-expanded order mismatch: " + r[0] + " vs " + r[1]);
                Assert(Convert.ToInt32(r[2]) == csV15A && Convert.ToInt32(r[3]) == csV15B && csV15A == 2,
                    "V15 params ctor covariance/optional mismatch: " + r[2] + " vs " + r[3]);
                Assert((string)r[4] == "0.0000000001" && (string)r[6] == "0.0000000001",
                    "V16 1e-10 should select decimal: " + r[4] + " / " + r[6]);
                Assert((string)r[5] == "object" && (string)r[7] == "object",
                    "V16 1e-100 decimal underflow should select object: " + r[5] + " / " + r[7]);
                Assert((string)r[8] == csHierA && (string)r[9] == csHierB && csHierA == "derived",
                    "Hierarchy overload order mismatch: " + r[8] + " vs " + r[9]);
                Assert((string)r[10] == csH5A && (string)r[11] == csH5B && csH5A == "derived",
                    "W22 deep H5 hierarchy overload mismatch: " + r[10] + " vs " + r[11]);
                Assert(Convert.ToInt32(r[12]) == csW16A && Convert.ToInt32(r[13]) == csW16B && csW16A == 2,
                    "W16 array covariance vs expanded params mismatch: " + r[12] + " vs " + r[13]);
                Assert(Convert.ToInt32(r[14]) == 16777217 && Convert.ToInt32(r[15]) == 16777217 && Convert.ToInt32(r[16]) == 16777217,
                    $"W06 16777217.0 float rounding precision loss: A={r[14]} B={r[15]} int={r[16]}");
                Assert(Convert.ToInt32(r[17]) == 16777216 && Convert.ToInt32(r[18]) == 16777218,
                    $"W06 exact float neighbors mismatch: {r[17]} / {r[18]}");
                Assert((string)r[19] == "float" && (string)r[20] == "object",
                    $"W06 float-vs-object regression: 0.1->{r[19]}, 1e300->{r[20]}");
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void ExecCodeEmitV04(LuaEnv env)
        {
            int top0 = LuaAPI.lua_gettop(RawL(env));
            var d1 = env.DoString("return function(x) return x + 1, 99 end")[0] as LuaFunction;
            var del1 = d1.Cast<V04InOut>();
            d1.Dispose();
            int x = 7;
            del1(in x, out int y);
            Assert(x == 7, "V04 CodeEmit mutated readonly `in` param from 7 to " + x);
            Assert(y == 8, "V04 CodeEmit read wrong `out` value: expected 8, got " + y);

            var d2 = env.DoString("return function(a, b) return a * 10, b + 5, 'ok', 999 end")[0] as LuaFunction;
            var del2 = d2.Cast<V04Mixed>();
            d2.Dispose();
            int a = 7, b = 10;
            int ret = del2(in a, ref b, out string c);
            Assert(ret == 70 && a == 7 && b == 15 && c == "ok",
                "V04 CodeEmit mixed (ret,in,ref,out) mismatch: ret=" + ret + " a=" + a + " b=" + b + " c=" + c);

            // W10: Dynamic interface proxy with readonly `in` parameter must copy modreq(InAttribute)
            var t10 = env.DoString("return { Run = function(self, v) return v + 10 end }")[0] as LuaTable;
            var box10 = t10.Cast<IW10Box>();
            t10.Dispose();
            int iv = 7;
            int r10 = box10.Run(in iv);
            Assert(r10 == 17 && iv == 7, "W10 CodeEmit interface `in` param failed: r10=" + r10 + " iv=" + iv);
            ((IDisposable)box10).Dispose();
            Assert(LuaAPI.lua_gettop(RawL(env)) == top0, "V04/W10 CodeEmit leaked Lua stack");
        }

        static void RunOracle3_CodeEmitV04()
        {
            var env = new LuaEnv();
            ExecCodeEmitV04(env);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            env.Dispose();
        }

        static void RunOracle4_LifecycleEventsAndHandles()
        {
            // V05: Multicast notify-before-attach + attach-before-notify + duplicate multicast + randomized shadow model
            using (var env = new LuaEnv())
            {
                foreach (bool notifyFirst in new[] { true, false })
                {
                    var pub = new V05NotifyFirstPub { NotifyBeforeAttach = notifyFirst };
                    env.Global.Set("pub", pub);
                    env.DoString(@"
                        local d
                        local a = CS.DiffOracle.V05NotifyFirstPub.Wrap(function() pub:Ready('-', d) end)
                        local b = CS.DiffOracle.V05NotifyFirstPub.Wrap(function() end)
                        d = CS.DiffOracle.V05NotifyFirstPub.Combine(a, b)
                        pub:Ready('+', d)
                        d = nil; a = nil; b = nil
                    ");
                    env.DetachEvents();
                    Assert(pub.ListenerCount == 0, "V05 multicast listener leaked (notifyFirst=" + notifyFirst + "): count=" + pub.ListenerCount);

                    // Duplicate multicast a + a under notify-before-attach
                    var pubDup = new V05NotifyFirstPub { NotifyBeforeAttach = notifyFirst };
                    env.Global.Set("pubDup", pubDup);
                    env.DoString(@"
                        local d
                        local a = CS.DiffOracle.V05NotifyFirstPub.Wrap(function() pubDup:Ready('-', d) end)
                        d = CS.DiffOracle.V05NotifyFirstPub.Combine(a, a)
                        pubDup:Ready('+', d)
                        d = nil; a = nil
                    ");
                    env.DetachEvents();
                    Assert(pubDup.ListenerCount == 0, "V05 duplicate multicast listener leaked (notifyFirst=" + notifyFirst + "): count=" + pubDup.ListenerCount);
                }

                // Seeded property state machine: 60 steps mixing single/multicast adds, removes, reentrancy, and DetachEvents
                var rng = new Random(20261218);
                var pState = new V05NotifyFirstPub();
                env.Global.Set("pState", pState);
                env.DoString(@"
                    _ev_cbs = {}
                    for i = 1, 6 do
                        _ev_cbs[i] = CS.DiffOracle.V05NotifyFirstPub.Wrap(function() end)
                    end
                ");
                for (int step = 0; step < 60; ++step)
                {
                    pState.NotifyBeforeAttach = (step & 1) == 0;
                    int op = rng.Next(4);
                    int idx = rng.Next(1, 7);
                    int idx2 = rng.Next(1, 7);
                    if (op == 0) env.DoString($"pState:Ready('+', _ev_cbs[{idx}])");
                    else if (op == 1) env.DoString($"pState:Ready('-', _ev_cbs[{idx}])");
                    else if (op == 2) env.DoString($"pState:Ready('+', CS.DiffOracle.V05NotifyFirstPub.Combine(_ev_cbs[{idx}], _ev_cbs[{idx2}]))");
                    else env.DoString($"pState:Ready('-', CS.DiffOracle.V05NotifyFirstPub.Combine(_ev_cbs[{idx}], _ev_cbs[{idx2}]))");
                }
                env.DetachEvents();
                Assert(pState.ListenerCount == 0, "Event property state machine left " + pState.ListenerCount + " listeners after DetachEvents!");
                env.DoString("_ev_cbs = nil");
            }

            // V06: Override virtual event with separate backing field AND with List<Action> store
            using (var env = new LuaEnv())
            {
                var pub = new V06DerivedPub();
                var pubList = new V06DerivedListPub();
                env.Global.Set("pub6", pub);
                env.Global.Set("pub6List", pubList);
                env.DoString(@"
                    pub6:Ready('+', function(v) end)
                    pub6List:Ready('+', function(v) end)
                ");
                env.DetachEvents();
                Assert(pub.RemoveCalls == 1 && pub.ListenerCount == 1, "V06 first DetachEvents unexpected state");
                Assert(pubList.RemoveCalls == 1 && pubList.ListenerCount == 1, "V06-List first DetachEvents unexpected state");
                env.DetachEvents();
                Assert(pub.RemoveCalls == 2 && pub.ListenerCount == 0, "V06 second DetachEvents did NOT retry override event!");
                Assert(pubList.RemoveCalls == 2 && pubList.ListenerCount == 0, "V06-List second DetachEvents did NOT retry override list event!");
            }

            // V08 & V21: LuaBase.GetHashCode 64-bit safety, wrapper equality, removal after Dispose, and resilient env.Global
            using (var env = new LuaEnv())
            {
                int topBefore = LuaAPI.lua_gettop(RawL(env));
                var map = new Dictionary<LuaBase, int>();
                var tables = new List<LuaTable>();
                for (int i = 0; i < 30; ++i)
                {
                    var t = env.NewTable();
                    map[t] = i;
                    tables.Add(t);
                }
                var f = env.LoadString("return 1");
                map[f] = 999;
                Assert(LuaAPI.lua_gettop(RawL(env)) == topBefore, "V08 GetHashCode leaked Lua stack");

                // Two distinct wrappers to same Lua table must share GetHashCode & Equals
                env.Global.Set("sharedTbl", tables[0]);
                var alias = env.Global.Get<LuaTable>("sharedTbl");
                Assert(tables[0].GetHashCode() == alias.GetHashCode() && tables[0].Equals(alias), "V08 wrapper hash/equality mismatch");
                Assert(map[alias] == 0, "V08 Dictionary lookup via second wrapper failed");

                // Disposing wrapper preserves hash code so Dictionary.Remove succeeds
                int hashBefore = tables[0].GetHashCode();
                tables[0].Dispose();
                Assert(tables[0].GetHashCode() == hashBefore, "V08 GetHashCode changed after Dispose!");
                Assert(map.Remove(tables[0]), "V08 Dictionary.Remove failed for disposed LuaTable!");
                int fHash = f.GetHashCode();
                f.Dispose();
                Assert(f.GetHashCode() == fHash && map.Remove(f), "V08 Dictionary.Remove failed for disposed LuaFunction!");
                alias.Dispose();
                for (int i = 1; i < tables.Count; ++i) tables[i].Dispose();

                // V21: disposing env.Global wrapper must not break future env.Global access
                env.Global.Set("v21x", 123);
                LuaTable staleGlobal;
                using (var g = env.Global)
                {
                    staleGlobal = g;
                    Assert(g.Get<int>("v21x") == 123, "V21 initial Global read failed");
                }
                bool threwDisposed = false;
                try { staleGlobal.Get<int>("v21x"); }
                catch (ObjectDisposedException) { threwDisposed = true; }
                Assert(threwDisposed, "V21 disposed g wrapper did not throw ObjectDisposedException");
                Assert(env.Global.Get<int>("v21x") == 123, "V21 env.Global failed after prior wrapper was disposed!");

                // W20: Rebuilding env.Global after Lua overwrites `_G` must still return the real global table!
                env.DoString("w20x = 1; _G = { w20x = 2 }");
                Assert(env.Global.Get<int>("w20x") == 1, "W20 initial Global.Get w20x != 1");
                env.Global.Dispose();
                Assert(env.Global.Get<int>("w20x") == 1, "W20 rebuilt env.Global returned overwritten _G table!");
                Assert(Convert.ToInt32(env.DoString("return w20x")[0]) == 1, "W20 DoString w20x != 1");
            }

            // W13: Dictionary.Remove(t) and t.Dispose() must succeed cleanly AFTER LuaEnv.Dispose()!
            {
                LuaTable t13a, t13b;
                var map13 = new Dictionary<LuaTable, int>();
                using (var env13 = new LuaEnv())
                {
                    t13a = env13.NewTable();
                    t13b = env13.NewTable();
                    map13[t13a] = 10;
                    map13[t13b] = 20;
                    Assert(map13.ContainsKey(t13a), "W13 pre-dispose ContainsKey failed");
                }
                Assert(t13a.Equals(t13a) && !t13a.Equals(t13b), "W13 post-env-dispose Equals failed");
                Assert(map13.Remove(t13a) && map13.Remove(t13b) && map13.Count == 0, "W13 post-env-dispose Dictionary.Remove failed!");
                t13a.Dispose();
                t13b.Dispose();
            }

            // V11 + W07: Nested failing delay loader rolls back failing-type cached userdata (V11)
            //            while PRESERVING shared-metatable arrays pushed during the failing loader (W07)!
            using (var env = new LuaEnv())
            {
                var tr = TranslatorOf(env);
                var instA = new V11A();
                var arrW07 = new int[1];
                int loadCountA = 0;
                tr.DelayWrapLoader(typeof(V11B), L =>
                {
                    Utils.ReflectionWrap(L, typeof(V11B), false);
                    env.Global.Set("held", instA);
                    env.Global.Set("w07a", arrW07);
                });
                tr.DelayWrapLoader(typeof(V11A), L =>
                {
                    loadCountA++;
                    if (loadCountA == 1)
                    {
                        tr.GetTypeId(L, typeof(V11B));
                        throw new InvalidOperationException("intentional A load failure");
                    }
                    Utils.ReflectionWrap(L, typeof(V11A), false);
                });

                bool threwLoad = false;
                try { tr.GetTypeId(RawL(env), typeof(V11A)); }
                catch (InvalidOperationException) { threwLoad = true; }
                Assert(threwLoad && loadCountA == 1, "V11 first load did not fail as expected");

                // W07 check: re-pushing arrW07 must preserve Lua userdata identity & table key lookup!
                env.Global.Set("w07b", arrW07);
                var rw07 = env.DoString("local d = { [w07a] = 42 }; return rawequal(w07a, w07b), d[w07b]");
                Assert((bool)rw07[0] && Convert.ToInt32(rw07[1]) == 42,
                    $"W07 REGRESSION: failed type loader corrupted shared-metatable array identity! eq={rw07[0]} val={rw07[1]}");

                env.Global.Set("retry", instA);
                Assert(loadCountA == 2, "V11 retry did not re-enter A delay loader (loadCountA=" + loadCountA + ")");
                var r11 = env.DoString("return rawequal(held, retry), retry:Ping()");
                Assert(!(bool)r11[0], "V11 retry reused broken held userdata!");
                Assert(Convert.ToInt32(r11[1]) == 42, "V11 retry:Ping() failed");
            }

            // V12: Deep alternating C#<->Lua GC ring (33 and 40 layers) converges on FIRST Dispose()
            foreach (int depth in new[] { 33, 40 })
            {
                var env = new LuaEnv();
                BuildDeepRing(env, depth);
                GC.Collect();
                GC.WaitForPendingFinalizers();
                env.Dispose(); // Must NOT throw on first attempt!
            }
            // Verify genuinely live callback still throws quickly
            {
                var env = new LuaEnv();
                RunV12LiveCallbackReject(env);
                GC.Collect();
                GC.WaitForPendingFinalizers();
                env.Dispose();
            }

            // Static Lead #2: GC finalizer reentrant Push during xlua_pushcsobj must yield rawequal userdata
            using (var env = new LuaEnv())
            {
                var target = new ReentryTarget();
                bool fired = false;
                env.Global.Set("reenterPush", (Action)(() =>
                {
                    if (!fired)
                    {
                        fired = true;
                        env.Global.Set("reentered", target);
                    }
                }));
                // Trigger Lua GC finalizers synchronously during allocation by creating garbage with __gc
                env.DoString(@"
                    local mt = { __gc = function() reenterPush() end }
                    _garb = {}
                    for i = 1, 256 do
                        local u = newproxy and newproxy(true) or setmetatable({}, mt)
                        _garb[i] = u
                    end
                    _garb = nil
                    collectgarbage('setpause', 100)
                    collectgarbage('setstepmul', 1000)
                ");
                env.Global.Set("outer", target);
                env.DoString("collectgarbage('collect')");
                var eq = env.DoString("return (reentered == nil) or rawequal(outer, reentered)")[0];
                Assert((bool)eq, "Static Lead #2 REGRESSION: reentrant Push produced distinct userdata!");
            }
        }

        static void RunOracle_W15GetKeys()
        {
#if !THREAD_SAFE && !HOTFIX_ENABLE
            using (var env = new LuaEnv())
            {
                foreach (var expr in new[] { "return { Alpha = 7 }", "return { [1] = 7 }", "return { Alpha = 7, skip = 9 }" })
                {
                    var tbl = env.DoString(expr)[0] as LuaTable;
                    var keys = new List<W15Mode>(tbl.GetKeys<W15Mode>());
                    Assert(keys.Count == 1 && keys[0] == W15Mode.Alpha,
                        $"W15 GetKeys<W15Mode>() failed on '{expr}': count={keys.Count}");
                    tbl.Dispose();
                }
            }
#endif
        }

        static void RunOracle4_InlineVectorV07()
        {
#if XZLUA_INLINE_VECTORS
            using (var env = new LuaEnv())
            {
                env.Global.Set("va", new Vector3(1, 2, 3));
                env.Global.Set("vb", new Vector3(4, 5, 6));
                var r = env.DoString(@"
                    local a = va
                    local b = vb
                    local mt = debug.getmetatable(a)
                    local orig_setter = rawget(mt, '__newindex')
                    rawset(mt, '__newindex', function(_, k, v) orig_setter(b, k, v) end)
                    a.x = 7
                    rawset(mt, '__newindex', orig_setter)
                    local ax, ay, az = a.x, a.y, a.z
                    -- After restoring orig_setter, U20 direct field write must still work!
                    a.x = 9
                    local ax2 = a.x
                    return ax, ay, az, ax2
                ");
                Assert(Convert.ToSingle(r[0]) == 1f && Convert.ToSingle(r[1]) == 2f && Convert.ToSingle(r[2]) == 3f,
                    $"V07 REGRESSION: inline vector a clobbered to ({r[0]},{r[1]},{r[2]})!");
                Assert(Convert.ToSingle(r[3]) == 9f, "V07/U20 restored direct write failed: " + r[3]);
            }
#endif
        }
    }
}
'''


def lint_architecture():
    """Verify single-source-of-truth structural invariants in patched sources & templates."""
    with scratch() as td:
        work = Path(td) / 'arch-lint'
        shutil.copytree(ROOT / 'vendor/Tencent-xLua/Assets/XLua/Src', work / 'Assets/XLua/Src')
        patchset.replay(work, True)
        src = work / 'Assets/XLua/Src'

        # 1. Unified enum parsing (V01)
        ot = (src / 'ObjectTranslator.cs').read_text('utf8', errors='replace')
        oc = (src / 'ObjectCasters.cs').read_text('utf8', errors='replace')
        assert 'ObjectCasters.TryReadEnumValue(' in ot, 'ObjectTranslator.TranslateToEnumToTop bypasses ObjectCasters.TryReadEnumValue!'
        assert 'TryReadEnumValue(' in oc, 'ObjectCasters missing TryReadEnumValue!'

        # 2. Unified script BOM loader (V20)
        le = (src / 'LuaEnv.cs').read_text('utf8', errors='replace')
        slc = (src / 'StaticLuaCallbacks.cs').read_text('utf8', errors='replace')
        assert 'internal static int LoadBuffer(' in le, 'LuaEnv missing unified LoadBuffer!'
        assert 'LuaAPI.xluaL_loadbuffer(' not in slc, 'StaticLuaCallbacks still calls raw xluaL_loadbuffer directly!'
        assert le.count('LuaAPI.xluaL_loadbuffer(') == 1, 'LuaEnv should call xluaL_loadbuffer ONLY inside LoadBuffer!'

        # 3. Unified parameter direction across MethodDescription, CodeEmit, and Templates (V04)
        ce = (src / 'CodeEmit.cs').read_text('utf8', errors='replace')
        assert 'MethodDescription.IsOutputByRef(' in ce, 'CodeEmit does not use MethodDescription.IsOutputByRef!'
        assert 'MethodDescription.IsPureOut(' in ce, 'CodeEmit does not use MethodDescription.IsPureOut!'
        tc = (src / 'Editor/Template/TemplateCommon.lua.txt').read_text('utf8', errors='replace')
        assert 'function IsOutputByRefParam(' in tc, 'TemplateCommon missing IsOutputByRefParam!'
        for tname in ('LuaDelegateBridge.tpl.txt', 'LuaInterfaceBridge.tpl.txt'):
            tpl = (src / 'Editor/Template' / tname).read_text('utf8', errors='replace')
            assert 'IsOutputByRefParam(' in tpl, f'{tname} does not use IsOutputByRefParam!'
            assert 'IsReadOnlyInParam(' in tpl, f'{tname} does not use IsReadOnlyInParam!'

        # 4. LuaWrapPusher plain table no-op update (Static Lead #4)
        wp = (src / 'Editor/Template/LuaWrapPusher.tpl.txt').read_text('utf8', errors='replace')
        assert 'else if (LuaAPI.lua_type(L, index) == LuaTypes.LUA_TTABLE)' in wp, 'LuaWrapPusher missing plain table update handling!'

        # 5. LuaBase 64-bit safe GetHashCode (V08)
        lb = (src / 'LuaBase.cs').read_text('utf8', errors='replace')
        assert 'pointer.ToInt32()' not in lb, 'LuaBase.GetHashCode still uses overflowing IntPtr.ToInt32()!'
        assert 'pointer.GetHashCode()' in lb, 'LuaBase.GetHashCode missing IntPtr.GetHashCode()!'

        # 6. ObjectTranslator.Update same-ref guard before RetireLayout (Static Lead #1)
        idx_refeq = ot.index('ReferenceEquals(current, obj)')
        idx_retire = ot.index('RetireLayout(L,index,false);')
        assert idx_refeq < idx_retire, 'ObjectTranslator.Update calls RetireLayout BEFORE ReferenceEquals check!'

        # 7. All lua_next loops copy keys before conversion (V10)
        lt = (src / 'LuaTable.cs').read_text('utf8', errors='replace')
        assert lt.count('LuaAPI.lua_pushvalue(L, keyIdx);') >= 3, 'LuaTable lua_next loops missing key copy!'
        assert 'LuaAPI.lua_pushvalue(L, keyIdx);' in oc, 'ObjectCasters IDictionary lua_next missing key copy!'

        # 8. 0.2.26 Single-Source-of-Truth architectural invariants
        assert 'HasCustomCaster(typeof(TValue))' in lt, 'W01 LuaTable.TryRead missing HasCustomCaster guard!'
        lf = (src / 'LuaFunction.cs').read_text('utf8', errors='replace')
        assert 'HasCustomCaster(typeof(TResult))' in lf, 'W01 LuaFunction.Func VmPair missing HasCustomCaster guard!'
        assert 'Resources.Load<UnityEngine.TextAsset>(' in slc, 'W23 StaticLuaCallbacks.LoadFromResource missing typed Resources.Load<TextAsset>!'
        assert 'Enum.GetUnderlyingType(typeOfLeft) == typeof(ulong)' in slc, 'W09 StaticLuaCallbacks EnumAnd/EnumOr missing ulong branch!'
        assert 'if (type.IsInterface())' in slc and 'type.GetInterfaces()' in slc, 'W27 GetGenericMethod missing parent interface scan!'
        assert 'GetRequiredCustomModifiers()' in ce, 'W10 CodeEmit.defineImplementMethod missing custom modifiers!'
        assert 'if (ReferenceEquals(this, o)) return true;' in lb, 'W13 LuaBase.Equals missing fast ReferenceEquals check!'
        assert 'globalRef' in le, 'W20 LuaEnv missing dedicated globalRef for Global rebuild!'
        assert 'else if (LuaAPI.lua_type(L, index) == LuaTypes.LUA_TTABLE)' in ot, 'Lead #2 ObjectTranslator.Update missing plain table no-op!'
        ib_tpl = (src / 'Editor/Template/LuaInterfaceBridge.tpl.txt').read_text('utf8', errors='replace')
        assert 'indexer:GetIndexParameters()' in ib_tpl, 'W24 LuaInterfaceBridge.tpl.txt missing GetIndexParameters()!'
        assert ':GetParameters()[0]' not in ib_tpl, 'W24 LuaInterfaceBridge.tpl.txt still hardcodes first indexer param!'

    return True


def _setup_env(work: Path):
    ed = csc_matrix.find_unity_editor_data()
    if ed is None or not (ed / 'NetCoreRuntime/dotnet.exe').is_file():
        return None
    dotnet = ed / 'NetCoreRuntime/dotnet.exe'
    live_pkg = funplus_upm.stage_managed_tree(work / 'live-pkg')
    rt_files = sorted((live_pkg / 'Runtime').rglob('*.cs'))
    net6_dir = ed / 'NetCoreRuntime/shared/Microsoft.NETCore.App/6.0.21'
    net6_refs = sorted(
        p for p in net6_dir.glob('*.dll')
        if p.name.startswith(('System.', 'Microsoft.', 'netstandard', 'mscorlib'))
        and '.Native.' not in p.name
        and p.name != 'System.Private.CoreLib.dll'
    )
    net6_refs.insert(0, net6_dir / 'System.Private.CoreLib.dll')
    shim_cs = work / 'UnityEngineShim.cs'
    shim_cs.write_text(mrt.UNITY_SHIM_CS, encoding='utf8')
    rc, out, shim_dll = csc_matrix._run_csc(ed, work, 'UnityEngineShim', [shim_cs], net6_refs, [])
    if rc != 0:
        raise AssertionError(f'UnityEngineShim compile failed:\n{out}')
    return ed, dotnet, rt_files, [*net6_refs, shim_dll], shim_dll


def _build_variant(ed: Path, work: Path, tag: str, rt_files, base_refs, shim_dll: Path, defines: list[str]):
    vdir = work / f'var-{tag}'
    vdir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(shim_dll, vdir / shim_dll.name)
    rc_r, out_r, rt_dll = csc_matrix._run_csc(ed, vdir, 'XZLua.Runtime', rt_files, base_refs, defines)
    if rc_r != 0:
        raise AssertionError(f'{tag} Runtime compile failed:\n{out_r}')

    late_dll = None
    late_dll2 = None
    if tag == 'default':
        late_cs = vdir / 'LateExtAsm.cs'
        late_cs.write_text(LATE_ASM_CS, encoding='utf8')
        rc_l, out_l, late_dll = csc_matrix._run_csc(ed, vdir, 'LateExtAsm', [late_cs], [*base_refs, rt_dll], defines)
        if rc_l != 0:
            raise AssertionError(f'LateExtAsm compile failed:\n{out_l}')
        late_cs2 = vdir / 'LateExtAsm2.cs'
        late_cs2.write_text(LATE_ASM2_CS, encoding='utf8')
        rc_l2, out_l2, late_dll2 = csc_matrix._run_csc(ed, vdir, 'LateExtAsm2', [late_cs2], [*base_refs, rt_dll], defines)
        if rc_l2 != 0:
            raise AssertionError(f'LateExtAsm2 compile failed:\n{out_l2}')

    drv_cs = vdir / f'DiffOracle_{tag}.cs'
    drv_cs.write_text(DRIVER_CS, encoding='utf8')
    rc_d, out_d, drv_dll = csc_matrix._run_csc(
        ed, vdir, f'DiffOracle_{tag}', [drv_cs],
        [*base_refs, rt_dll], defines, target='exe',
    )
    if rc_d != 0:
        raise AssertionError(f'{tag} Driver compile failed:\n{out_d}')
    (vdir / f'DiffOracle_{tag}.runtimeconfig.json').write_text(json.dumps({
        'runtimeOptions': {
            'tfm': 'net6.0',
            'framework': {'name': 'Microsoft.NETCore.App', 'version': '6.0.21'},
        }
    }, indent=2) + '\n', encoding='utf8')
    return vdir, drv_dll, late_dll, late_dll2


def _run_variant(dotnet: Path, vdir: Path, drv_dll: Path, dll_path: Path, mode: str, fast: bool = True, late_dll: Path | None = None, late_dll2: Path | None = None):
    shutil.copy2(dll_path, vdir / 'xlua.dll')
    cmd = [str(dotnet), str(drv_dll), mode, '1' if fast else '0']
    if late_dll is not None:
        cmd.append(str(late_dll))
    if late_dll2 is not None:
        cmd.append(str(late_dll2))
    proc = subprocess.run(
        cmd,
        cwd=vdir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf8',
        errors='replace',
        timeout=90,
    )
    if proc.returncode != 0 or 'ORACLE_PASS=' not in proc.stdout:
        raise AssertionError(
            f'Managed differential gate failed (var={vdir.name}, mode={mode}, fast={fast}, eng={dll_path.parent.name}, rc={proc.returncode}):\n'
            f'{proc.stdout}'
        )
    return proc.stdout.strip()


def run_managed_differential_gate():
    lint_architecture()
    if os.name != 'nt':
        return {'skipped': True, 'lintOk': True, 'ok': True}
    with scratch() as td:
        work = Path(td)
        env_info = _setup_env(work)
        if env_info is None:
            return {'skipped': True, 'lintOk': True, 'ok': True}
        ed, dotnet, rt_files, base_refs, shim_dll = env_info
        dlls = funplus_upm.resolve_win64_dlls()
        base_defs = [
            'UNITY_2022_3_OR_NEWER', 'UNITY_STANDALONE_WIN', 'UNITY_64',
            'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1', 'THREAD_SAFE',
        ]

        results = {}
        # 1. Default 3-engine x FastPath ON/OFF (Oracles 1-4)
        def_dir, def_drv, late_dll, late_dll2 = _build_variant(ed, work, 'default', rt_files, base_refs, shim_dll, base_defs)
        for tag in ('bridge', 'aot', 'jit'):
            for fast in (True, False):
                out = _run_variant(dotnet, def_dir, def_drv, dlls[tag], 'default', fast=fast, late_dll=late_dll, late_dll2=late_dll2)
                assert 'ORACLE_PASS=4' in out, out
                results[f'{tag}_fast{int(fast)}'] = out

        # 2. UNITY_EDITOR non-Gen CodeEmit (Oracle 3 V04 + W10)
        ed_dir, ed_drv, _, _ = _build_variant(ed, work, 'editor', rt_files, base_refs, shim_dll, [*base_defs, 'UNITY_EDITOR'])
        out_ed = _run_variant(dotnet, ed_dir, ed_drv, dlls['aot'], 'editor_v04', fast=True)
        assert 'ORACLE_PASS=1' in out_ed, out_ed
        results['editor_v04'] = out_ed

        # 3. XZLUA_INLINE_VECTORS opt-in (Oracle 4 V07 across E1 & E2)
        inl_dir, inl_drv, _, _ = _build_variant(ed, work, 'inline', rt_files, base_refs, shim_dll, [*base_defs, 'XZLUA_INLINE_VECTORS'])
        for tag in ('aot', 'jit'):
            out_inl = _run_variant(dotnet, inl_dir, inl_drv, dlls[tag], 'inline_v07', fast=True)
            assert 'ORACLE_PASS=1' in out_inl, out_inl
            results[f'{tag}_inline_v07'] = out_inl

        # 4. Non-THREAD_SAFE variant (W15 GetKeys<W15Mode>() parity)
        nots_defs = [d for d in base_defs if d != 'THREAD_SAFE']
        nots_dir, nots_drv, _, _ = _build_variant(ed, work, 'nots', rt_files, base_refs, shim_dll, nots_defs)
        out_nots = _run_variant(dotnet, nots_dir, nots_drv, dlls['aot'], 'no_ts_w15', fast=True)
        assert 'ORACLE_PASS=1' in out_nots, out_nots
        results['aot_no_ts_w15'] = out_nots

        return {'skipped': False, 'lintOk': True, 'ok': True, 'runs': len(results), 'results': results}


if __name__ == '__main__':
    rep = run_managed_differential_gate()
    print(json.dumps(rep, indent=2))
