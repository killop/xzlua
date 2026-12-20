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
using System.IO;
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
            // AC03: Direct-bound event accessor for AC03DirectPub (distinct from Z02ListEventPub reflection fallback)
            if (q.Kind == Operation.Event && q.Owner == typeof(DiffOracle.AC03DirectPub) &&
                q.A == typeof(Action<int>))
            {
                q.Event = BindEvent<DiffOracle.AC03DirectPub, Action<int>>(q.Method);
                return;
            }
            // #34: Direct open-delegate signatures for expanded CallFast (instance 0-arg, bool, string, numbers, static Vector3)
            if (q.Kind == Operation.Instance && q.Owner == typeof(DiffOracle.CallFast34Inst))
            {
                if (q.B == null && q.C == null && q.D == null && q.Result == typeof(bool))
                { q.Factory = Function<DiffOracle.CallFast34Inst, bool>; q.Found = true; return; }
                if (q.B == typeof(bool) && q.C == null && q.D == null && q.Result == typeof(void))
                { q.Factory = Procedure<DiffOracle.CallFast34Inst, bool>; q.Found = true; return; }
                if (q.B == typeof(string) && q.C == null && q.D == null && q.Result == typeof(int))
                { q.Factory = Function<DiffOracle.CallFast34Inst, string, int>; q.Found = true; return; }
                if (q.B == typeof(float) && q.C == typeof(float) && q.D == typeof(float) && q.Result == typeof(float))
                { q.Factory = Function<DiffOracle.CallFast34Inst, float, float, float, float>; q.Found = true; return; }
            }
            if (q.Kind == Operation.Static && q.Owner == typeof(DiffOracle.CallFast34Inst) &&
                q.A == typeof(Vector3) && q.B == typeof(Vector3) && q.C == null && q.D == null && q.Result == typeof(float))
            {
                q.Factory = Function<Vector3, Vector3, float>;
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

    // --- 0.2.27 Oracle types (X01-X10 + WorldX #1/#2/#5/#7) ---
    public static class X01OutShortFirst
    {
        public static int F(int? x, out int a, out int b) { a = 1; b = 2; return 1; }
        public static int F(int? x, string s, out int a) { a = 3; return 2; }
    }

    public static class X01OutLongFirst
    {
        public static int F(int? x, string s, out int a) { a = 3; return 2; }
        public static int F(int? x, out int a, out int b) { a = 1; b = 2; return 1; }
    }

    public static class X01IntShortFirst
    {
        public static int F(int x, out int a, out int b) { a = 1; b = 2; return 1; }
        public static int F(int x, string s, out int a) { a = 3; return 2; }
    }

    public static class X02MultiA
    {
        public static int F(float x, int y) => (int)x;
        public static int F(int x, float y) => x;
    }

    public static class X02MultiB
    {
        public static int F(int x, float y) => x;
        public static int F(float x, int y) => (int)x;
    }

    [CSharpCallLua]
    public delegate int X03ValueFn(int x);

    [CSharpCallLua]
    public interface IX03Reader
    {
        int ReadStatus();
    }

    [CSharpCallLua]
    public interface IX03ReaderPost
    {
        int ReadStatus();
    }

    public interface IX0409Grid
    {
        int this[int row, int @class] { get; set; }
        int Run(int @class, int @params);
    }

    public static class X05ParamsA
    {
        public static int F(params int[] a) => a.Length;
        public static int F(int x, params int[] a) => a.Length;
    }

    public static class X05ParamsB
    {
        public static int F(int x, params int[] a) => a.Length;
        public static int F(params int[] a) => a.Length;
    }

    public class X06Base
    {
        protected int val = 7;
        public virtual int this[int i] { get => val; set => val = value; }
    }

    public class X06OverrideGet : X06Base
    {
        public override int this[int i] { get => base[i]; }
    }

    public class X06NewHide : X06Base
    {
        public new int this[int i] { get => 99; }
    }

    public class X06BaseRo
    {
        public virtual int this[int i] { get => 7; }
    }

    public class X06OverrideRo : X06BaseRo
    {
        public override int this[int i] { get => base[i] + 1; }
    }

    public interface IX08Parent
    {
        int get_status();
    }

    [CSharpCallLua]
    public interface IX08Child : IX08Parent
    {
        int Prop { get; }
    }

    public class X10Outer { public int Id = 10; }
    public class X10Inner { public int Id = 20; }
    public class X10OuterFail { public int Id = 30; }
    public class X10InnerFail { public int Id = 40; }

    public enum Wx1Enum { None = 0, Alpha = 1, Beta = 2 }
    public struct Wx1RecurseStruct { public int V; }

    public class Wx2Material : UnityEngine.Object { public string Name = "mat"; }

    public class Wx2Host
    {
        public Wx1Enum Mode { get; set; }
        public Wx2Material Target { get; set; } = new Wx2Material();
        public int OptSeenA;
        public int OptSeenB;

        public static string SetPair(string k, string v) => k + "=" + v;
        public int OptMethod(int a, int b = 7) { OptSeenA = a; OptSeenB = b; return a * 100 + b; }
        public string SingleMix(bool flag, int num, double dbl, Wx1Enum mode)
            => $"{flag}:{num}:{(int)dbl}:{mode}";
        public string SetForceInactive(int src, bool inactive) => $"2:{src}:{inactive}";
        public string SetForceInactive(int src, bool inactive, bool immediate) => $"3:{src}:{inactive}:{immediate}";
        public string Ambig(int a, bool b) => "int";
        public string Ambig(string a, bool b) => "str";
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

    public class Z02ListEventPub
    {
        private readonly List<Action<int>> listeners = new List<Action<int>>();
        public bool ThrowAfter;
        public string ErrorMessage = "ev failed";
        public string InnerErrorMessage;
        public int RemoveCalls;
        public int ListenerCount => listeners.Count;
        public void ClearAll() => listeners.Clear();
        public event Action<int> Changed
        {
            add { listeners.Add(value); }
            remove
            {
                RemoveCalls++;
                if (ThrowAfter) listeners.Remove(value);
                if (InnerErrorMessage != null)
                    throw new InvalidOperationException(ErrorMessage, new Exception(InnerErrorMessage));
                throw new Exception(ErrorMessage);
            }
        }
    }

    public class AC03DirectPub
    {
        private readonly List<Action<int>> listeners = new List<Action<int>>();
        public string ErrorMessage = "err-direct";
        public string InnerErrorMessage = "details-direct";
        public int RemoveCalls;
        public int ListenerCount => listeners.Count;
        public event Action<int> Changed
        {
            add { listeners.Add(value); }
            remove
            {
                RemoveCalls++;
                listeners.Remove(value);
                throw new InvalidOperationException(ErrorMessage, new Exception(InnerErrorMessage));
            }
        }
    }

    public class AC01DelegateHolder
    {
        public Action Current;
        public int Called;
        public void Release() { Current = null; Called++; }
        [MethodImpl(MethodImplOptions.NoInlining)]
        public void Hold(LuaEnv env)
        {
            var fn = (LuaFunction)env.DoString("return function() end")[0];
            Current = fn.Cast<Action>();
            fn.Dispose();
        }
    }

    public class AB01NormalEventPub
    {
        private Action<int> handlers;
        public int RemoveCalls;
        public int ListenerCount => handlers == null ? 0 : handlers.GetInvocationList().Length;
        public event Action<int> Changed
        {
            add { handlers += value; }
            remove { RemoveCalls++; handlers -= value; }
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

    public static class PlanA23Host
    {
        public static string LogForLua(int level, IntPtr ptr, int len) =>
            level + ":" + (ptr != IntPtr.Zero ? "ok" : "null") + ":" + len;
        public static long PinPtr(IntPtr ptr) => ptr.ToInt64();
        public static string Pick(IntPtr p) => "intptr:" + p.ToInt64();
        public static string Pick(string s) => "string:" + s;
        public static string Pick(LuaTable t) => "table:" + (t != null ? "ok" : "null");
        public static IntPtr DirectPtr() => new IntPtr(19);
        public static IntPtr EchoPtr(IntPtr p) => p;
        public static void OutPtr(out IntPtr p) { p = new IntPtr(19); }
        public static object BoxedPtr() => (object)new IntPtr(19);
    }

    public static class Ad04OrderA
    {
        public static string Test(IntPtr? a, int b) => "ptr-int";
        public static string Test(string a, long b) => "str-long";
    }

    public static class Ad04OrderB
    {
        public static string Test(string a, long b) => "str-long";
        public static string Test(IntPtr? a, int b) => "ptr-int";
    }

    public struct PlanA24Point
    {
        public float x;
        public float y;
        public float z;
    }

    public struct PlanA24GCOptStruct
    {
        public int x;
        public int y;
    }

    public static class PlanA24Host
    {
        public static float AddPolygon(int layer, int id, PlanA24Point pos, float h, float[] pts, bool en)
        {
            float sum = layer + id + pos.x + pos.y + pos.z + h + (en ? 1f : 0f);
            if (pts != null) for (int i = 0; i < pts.Length; ++i) sum += pts[i];
            return sum;
        }
        public static int SumIntArray(int[] items)
        {
            int s = 0;
            if (items != null) for (int i = 0; i < items.Length; ++i) s += items[i];
            return s;
        }
        public static int SumBytes(byte[] data)
        {
            if (data == null) return -1;
            int s = 0;
            for (int i = 0; i < data.Length; ++i) s = s * 100 + data[i];
            return s;
        }
        public static string CheckByteMap(Dictionary<string, byte[]> map)
        {
            if (map == null || !map.TryGetValue("payload", out var arr) || arr == null)
                return "count=" + (map == null ? -1 : map.Count);
            return "count=" + map.Count + ":" + string.Join(",", arr);
        }
        public static int SumGCOpt(PlanA24GCOptStruct s) => s.x + s.y;
        public static int SumList(List<int> items)
        {
            int s = 0;
            if (items != null) foreach (var x in items) s += x;
            return s;
        }
        public static int SumDict(Dictionary<string, int> map)
        {
            int s = 0;
            if (map != null) foreach (var kv in map) s += kv.Key.Length * 10 + kv.Value;
            return s;
        }
        public static int SumIntDict(Dictionary<int, int> map)
        {
            int s = 0;
            if (map != null) foreach (var kv in map) s += kv.Key * 100 + kv.Value;
            return s;
        }
    }

    public static class PlanA25Host
    {
        public static int PropHits;
        public static float FastProp { get { ++PropHits; return 3.25f; } }
        public static int FastAdd(int a, int b) => a + b * 10;
        public static double FastScale(double x) => x * 2.5;
    }

    public class CallFast34Inst
    {
        public bool Flag { get; set; } = true;
        public void SetFlag(bool v) { Flag = v; }
        public int StrLen(string s) => s == null ? -1 : s.Length;
        public float Sum3(float x, float y, float z) => x + y * 2f + z * 3f;
        public static float VecDot(Vector3 a, Vector3 b) => a.x * b.x + a.y * b.y + a.z * b.z;
    }

    // AE01: Custom event publisher with an opaque backing store (no delegate/list field visible
    // to TryProbeCount -> returns Indeterminate when remove throws).
    public class AE01OpaqueEventPub
    {
        private readonly Dictionary<int, Delegate> _opaque = new Dictionary<int, Delegate>();
        private int _nextId;
        public bool FailRemove = true;
        public int RemoveCalls;
        public int ListenerCount => _opaque.Count;
        public event Action<int> Tick
        {
            add { if (value != null) _opaque[++_nextId] = value; }
            remove
            {
                RemoveCalls++;
                if (FailRemove) throw new InvalidOperationException("ae01-opaque-remove-fail");
                int foundKey = -1;
                foreach (var kv in _opaque)
                {
                    if (Equals(kv.Value, value)) { foundKey = kv.Key; break; }
                }
                if (foundKey >= 0) _opaque.Remove(foundKey);
            }
        }
        public void Fire(int v)
        {
            foreach (var d in new List<Delegate>(_opaque.Values))
                ((Action<int>)d)(v);
        }
    }

    public static class Program
    {
        [System.Runtime.InteropServices.DllImport("xlua", CallingConvention = System.Runtime.InteropServices.CallingConvention.Cdecl)]
        static extern IntPtr lua_newuserdata(IntPtr L, UIntPtr size);

        static void Assert(bool cond, string msg)
        {
            if (!cond) throw new Exception("ORACLE FAILURE: " + msg);
        }

        static IntPtr RawL(LuaEnv env) =>
            (IntPtr)typeof(LuaEnv).GetProperty("L", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(env);

        static IntPtr RawLField(LuaEnv env) =>
            (IntPtr)typeof(LuaEnv).GetField("rawL", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(env);

        static ObjectTranslator TranslatorOf(LuaEnv env) =>
            (ObjectTranslator)typeof(LuaEnv).GetField("translator", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(env);

        [MethodImpl(MethodImplOptions.NoInlining)]
        static WeakReference DropTempDelegateAB01(LuaEnv env)
        {
            var fn = (LuaFunction)env.DoString("return function() end")[0];
            var cb = fn.Cast<Action>();
            fn.Dispose();
            cb();
            return new WeakReference(cb);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunAB01HeldDelegateWithGcThrow(LuaEnv env, AB01NormalEventPub normalPub)
        {
            var fn = (LuaFunction)env.DoString("return function() ab01_hit = 99 end")[0];
            var held = fn.Cast<Action>();
            fn.Dispose();
            env.Global.Set("np", normalPub);
            env.DoString(@"
                np:Changed('+', function(x) end)
                collectgarbage('stop')
                local t = setmetatable({}, { __gc = function() error('gc failed') end })
            ");
            LuaException caught = null;
            try { env.Dispose(); }
            catch (LuaException ex) { caught = ex; }
            Assert(caught != null && caught.Message.Contains("gc failed"),
                $"AB01-held expected primary LuaException('gc failed'), got: {caught}");
            Assert(caught.Data["XZLua.DisposeCleanupException"] is InvalidOperationException,
                "AB01-held expected callback leak error attached in Data!");
            Assert(RawLField(env) != IntPtr.Zero, "AB01-held must keep VM open while C# holds delegate!");
            Assert(normalPub.RemoveCalls == 0, "AB01-held must not detach events when keeping VM open for retry!");
            held();
            Assert(env.Global.Get<int>("ab01_hit") == 99, "AB01-held delegate must remain callable while VM stays open!");
            GC.KeepAlive(held);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static void EnqueueFinalizableLuaTables(LuaEnv env, int count)
        {
            for (int i = 0; i < count; ++i)
            {
                var t = env.NewTable();
                t.Set("k", i);
            }
        }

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
                RunOracle3_CodeEmitV04(lateDll); passed++;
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

                // X06: Derived overriding only getter of virtual indexer must inherit base public setter,
                // while `new`-hiding and genuinely readonly indexers stay readonly, and W03 bad value throws.
                var x06Ov = new X06OverrideGet();
                var x06New = new X06NewHide();
                var x06Ro = new X06OverrideRo();
                env.Global.Set("x06Ov", x06Ov);
                env.Global.Set("x06New", x06New);
                env.Global.Set("x06Ro", x06Ro);
                var rx06 = env.DoString(@"
                    local r0 = x06Ov[1]
                    x06Ov[1] = 42
                    local r1 = x06Ov[1]
                    local okBad = pcall(function() x06Ov[1] = 'bad' end)
                    local rAfterBad = x06Ov[1]
                    local okNewWrite = pcall(function() x06New[1] = 12 end)
                    local newVal = x06New[1]
                    local okRoWrite = pcall(function() x06Ro[1] = 12 end)
                    local roVal = x06Ro[1]
                    return r0, r1, okBad, rAfterBad, okNewWrite, newVal, okRoWrite, roVal
                ");
                Assert(Convert.ToInt32(rx06[0]) == 7 && Convert.ToInt32(rx06[1]) == 42,
                    $"X06 inherited virtual indexer setter failed: before={rx06[0]} after={rx06[1]}");
                Assert(!(bool)rx06[2] && Convert.ToInt32(rx06[3]) == 42,
                    $"X06 W03 bad value on inherited setter failed: okBad={rx06[2]} val={rx06[3]}");
                Assert(!(bool)rx06[4] && Convert.ToInt32(rx06[5]) == 99,
                    $"X06 new-hiding indexer must remain readonly: ok={rx06[4]} val={rx06[5]}");
                Assert(!(bool)rx06[6] && Convert.ToInt32(rx06[7]) == 8,
                    $"X06 readonly virtual indexer must remain readonly: ok={rx06[6]} val={rx06[7]}");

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

            // X07: Pre-load xlua.private_accessible('TypeName') BEFORE type is ever loaded must expose base private overloads!
            using (var envX07 = new LuaEnv())
            {
                var rx07 = envX07.DoString(@"
                    xlua.private_accessible('DiffOracle.W17Derived')
                    local d = CS.DiffOracle.W17Derived()
                    return d:Pick(), d:Pick(2)
                ");
                Assert(Convert.ToInt32(rx07[0]) == 1 && Convert.ToInt32(rx07[1]) == 2,
                    $"X07 pre-load private_accessible by name lost base private overload: ({rx07[0]}, {rx07[1]})");
            }

            // WorldX #1: ObjectTranslator.Push(L, (object)gcOptEnum) must route through custom_push_funcs
            // and match PushAny & CS.Enum.Member, with reentrancy protection.
            using (var envWx1 = new LuaEnv())
            {
                var tr = TranslatorOf(envWx1);
                IntPtr rawL = RawL(envWx1);
                int enumTypeId = -1;
                int enumRef = -1;
                tr.RegisterPushAndGetAndUpdate<Wx1Enum>(
                    (L, val) =>
                    {
                        if (enumTypeId == -1) enumTypeId = tr.GetTypeId(L, typeof(Wx1Enum));
                        if (enumRef == -1)
                        {
                            Utils.LoadCSTable(L, typeof(Wx1Enum));
                            enumRef = LuaAPI.luaL_ref(L);
                        }
                        if (LuaAPI.xlua_tryget_cachedud(L, (int)val, enumRef) == 1) return;
                        IntPtr buff = LuaAPI.xlua_pushstruct(L, 4, enumTypeId);
                        CopyByValue.Pack(buff, 0, (int)val);
                        LuaAPI.lua_getref(L, enumRef);
                        LuaAPI.lua_pushvalue(L, -2);
                        LuaAPI.xlua_rawseti(L, -2, (int)val);
                        LuaAPI.lua_pop(L, 1);
                    },
                    (IntPtr L, int idx, out Wx1Enum val) =>
                    {
                        if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA)
                        {
                            IntPtr buff = LuaAPI.lua_touserdata(L, idx);
                            CopyByValue.UnPack(buff, 0, out int iv);
                            val = (Wx1Enum)iv;
                            return;
                        }
                        val = (Wx1Enum)tr.GetObject(L, idx, typeof(Wx1Enum));
                    },
                    (L, idx, val) => { }
                );
                // Reentrancy guard check: custom push calling Push(L, (object)v) must NOT stack overflow
                int reenterCalls = 0;
                tr.RegisterPushAndGetAndUpdate<Wx1RecurseStruct>(
                    (L, val) => { ++reenterCalls; tr.Push(L, (object)val); },
                    (IntPtr L, int idx, out Wx1RecurseStruct val) => { val = (Wx1RecurseStruct)tr.GetObject(L, idx, typeof(Wx1RecurseStruct)); },
                    (L, idx, val) => { }
                );
                tr.Push(rawL, (object)Wx1Enum.Alpha);
                LuaAPI.xlua_setglobal(rawL, "wx1_boxed");
                tr.PushAny(rawL, Wx1Enum.Alpha);
                LuaAPI.xlua_setglobal(rawL, "wx1_any");
                tr.Push(rawL, (object)new Wx1RecurseStruct { V = 77 });
                LuaAPI.xlua_setglobal(rawL, "wx1_rec");
                var rwx1 = envWx1.DoString(@"
                    local c = CS.DiffOracle.Wx1Enum.Alpha
                    return (wx1_boxed == c), rawequal(wx1_boxed, c), rawequal(wx1_boxed, wx1_any), wx1_rec.V
                ");
                Assert((bool)rwx1[0] && (bool)rwx1[1] && (bool)rwx1[2],
                    $"WorldX #1 Push(L, (object)enum) mismatch: eq={rwx1[0]} rawC={rwx1[1]} rawAny={rwx1[2]}");
                Assert(reenterCalls == 1 && Convert.ToInt32(rwx1[3]) == 77,
                    $"WorldX #1 Push reentrancy guard failed: calls={reenterCalls} V={rwx1[3]}");
            }

            // WorldX #5: OverridePushAndGetAndUpdate<Vector3> replaces codec & bumps codecVersion/UsesDefaultCodec
            using (var envWx5 = new LuaEnv())
            {
                var tr = TranslatorOf(envWx5);
                Action<IntPtr, Vector3> pushV1 = (L, v) =>
                {
                    LuaAPI.lua_createtable(L, 0, 3);
                    LuaAPI.xlua_pushasciistring(L, "x"); LuaAPI.lua_pushnumber(L, v.x); LuaAPI.lua_rawset(L, -3);
                    LuaAPI.xlua_pushasciistring(L, "y"); LuaAPI.lua_pushnumber(L, v.y); LuaAPI.lua_rawset(L, -3);
                    LuaAPI.xlua_pushasciistring(L, "z"); LuaAPI.lua_pushnumber(L, v.z); LuaAPI.lua_rawset(L, -3);
                };
                ObjectTranslator.GetFunc<Vector3> getV1 = (IntPtr L, int idx, out Vector3 v) =>
                {
                    int absIdx = idx > 0 ? idx : LuaAPI.lua_gettop(L) + idx + 1;
                    LuaAPI.xlua_pushasciistring(L, "x"); LuaAPI.lua_rawget(L, absIdx); float x = (float)LuaAPI.lua_tonumber(L, -1); LuaAPI.lua_pop(L, 1);
                    LuaAPI.xlua_pushasciistring(L, "y"); LuaAPI.lua_rawget(L, absIdx); float y = (float)LuaAPI.lua_tonumber(L, -1); LuaAPI.lua_pop(L, 1);
                    LuaAPI.xlua_pushasciistring(L, "z"); LuaAPI.lua_rawget(L, absIdx); float z = (float)LuaAPI.lua_tonumber(L, -1); LuaAPI.lua_pop(L, 1);
                    v = new Vector3(x, y, z);
                };
                tr.RegisterPushAndGetAndUpdate<Vector3>(pushV1, getV1, (L, i, v) => { });
                bool threwDup = false;
                try { tr.RegisterPushAndGetAndUpdate<Vector3>(pushV1, getV1, (L, i, v) => { }); }
                catch (InvalidOperationException) { threwDup = true; }
                Assert(threwDup, "WorldX #5 duplicate RegisterPushAndGetAndUpdate must still throw");

                // Warm up Vector3[] derived caster before overriding
                var preArr = envWx5.DoString("return CS.DiffOracle.V03Host.TakeVecArray({{x=2,y=3,z=4}})")[0];
                Assert(Convert.ToSingle(preArr) == 2f, "WorldX #5 pre-override Vector3[] failed");

                // Now override with array-indexed table codec {[1]=x,[2]=y,[3]=z}
                tr.OverridePushAndGetAndUpdate<Vector3>(
                    (L, v) =>
                    {
                        LuaAPI.lua_createtable(L, 3, 0);
                        LuaAPI.lua_pushnumber(L, v.x); LuaAPI.xlua_rawseti(L, -2, 1);
                        LuaAPI.lua_pushnumber(L, v.y); LuaAPI.xlua_rawseti(L, -2, 2);
                        LuaAPI.lua_pushnumber(L, v.z); LuaAPI.xlua_rawseti(L, -2, 3);
                    },
                    (IntPtr L, int idx, out Vector3 v) =>
                    {
                        LuaAPI.xlua_rawgeti(L, idx, 1); float x = (float)LuaAPI.lua_tonumber(L, -1); LuaAPI.lua_pop(L, 1);
                        LuaAPI.xlua_rawgeti(L, idx, 2); float y = (float)LuaAPI.lua_tonumber(L, -1); LuaAPI.lua_pop(L, 1);
                        LuaAPI.xlua_rawgeti(L, idx, 3); float z = (float)LuaAPI.lua_tonumber(L, -1); LuaAPI.lua_pop(L, 1);
                        v = new Vector3(x, y, z);
                    },
                    (L, idx, v) =>
                    {
                        if (LuaAPI.lua_istable(L, idx))
                        {
                            LuaAPI.lua_pushnumber(L, v.x); LuaAPI.xlua_rawseti(L, idx, 1);
                        }
                    }
                );
                tr.Push(RawL(envWx5), (object)new Vector3(9, 8, 7));
                LuaAPI.xlua_setglobal(RawL(envWx5), "wx5_v");
                var rwx5 = envWx5.DoString("return type(wx5_v), wx5_v[1], wx5_v[2], wx5_v[3], CS.DiffOracle.V03Host.TakeVecArray({{11,22,33}})");
                Assert((string)rwx5[0] == "table" && Convert.ToSingle(rwx5[1]) == 9f && Convert.ToSingle(rwx5[2]) == 8f &&
                       Convert.ToSingle(rwx5[3]) == 7f && Convert.ToSingle(rwx5[4]) == 11f,
                       $"WorldX #5 OverridePushAndGetAndUpdate<Vector3> failed: {string.Join(",", rwx5)}");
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

                // X01: Pure out-param tail placeholders across unequal input arities (both orders + int vs int? + fallback)
                var rx01 = env.DoString(@"
                    local a1, a2 = CS.DiffOracle.X01OutShortFirst.F(1, 'y', nil)
                    local b1, b2 = CS.DiffOracle.X01OutLongFirst.F(1, 'y', nil)
                    local c1, c2 = CS.DiffOracle.X01IntShortFirst.F(1, 'y', nil)
                    local d1, d2, d3 = CS.DiffOracle.X01OutShortFirst.F(1, {}, nil)
                    local e1, e2 = CS.DiffOracle.X01OutShortFirst.F(1, 'y')
                    return a1, a2, b1, b2, c1, c2, d1, d2, d3, e1, e2
                ");
                Assert(Convert.ToInt32(rx01[0]) == 2 && Convert.ToInt32(rx01[1]) == 3, $"X01 short-first failed: ({rx01[0]},{rx01[1]})");
                Assert(Convert.ToInt32(rx01[2]) == 2 && Convert.ToInt32(rx01[3]) == 3, $"X01 long-first failed: ({rx01[2]},{rx01[3]})");
                Assert(Convert.ToInt32(rx01[4]) == 2 && Convert.ToInt32(rx01[5]) == 3, $"X01 non-nullable int short-first failed: ({rx01[4]},{rx01[5]})");
                Assert(Convert.ToInt32(rx01[6]) == 1 && Convert.ToInt32(rx01[7]) == 1 && Convert.ToInt32(rx01[8]) == 2,
                    $"X01 table fallback to short sig failed: ({rx01[6]},{rx01[7]},{rx01[8]})");
                Assert(Convert.ToInt32(rx01[9]) == 2 && Convert.ToInt32(rx01[10]) == 3, $"X01 no-tail call failed");

                // X02: Multi-param float precision loss picks lossless (int, float) over lossy (float, int) in both orders
                var rx02 = env.DoString(@"
                    return CS.DiffOracle.X02MultiA.F(16777217.0, 1),
                           CS.DiffOracle.X02MultiB.F(16777217.0, 1),
                           CS.DiffOracle.X02MultiA.F(16777217, 1),
                           CS.DiffOracle.X02MultiB.F(16777217, 1),
                           CS.DiffOracle.X02MultiA.F(16777217.0, 1.0)
                ");
                for (int k = 0; k < 5; ++k)
                    Assert(Convert.ToInt32(rx02[k]) == 16777217, $"X02 multi-param precision loss case {k}: got {rx02[k]}");

                // X05: Two expanded params overloads tie-break by larger FixedParamCount matching C# regardless of order
                int csX05A = X05ParamsA.F(1, 2);
                int csX05B = X05ParamsB.F(1, 2);
                Assert(csX05A == 1 && csX05B == 1, "X05 C# ground truth sanity");
                var rx05 = env.DoString(@"
                    return CS.DiffOracle.X05ParamsA.F(1, 2),
                           CS.DiffOracle.X05ParamsB.F(1, 2),
                           CS.DiffOracle.X05ParamsA.F(1),
                           CS.DiffOracle.X05ParamsB.F(1),
                           CS.DiffOracle.X05ParamsA.F(),
                           CS.DiffOracle.X05ParamsB.F()
                ");
                Assert(Convert.ToInt32(rx05[0]) == 1 && Convert.ToInt32(rx05[1]) == 1,
                    $"X05 expanded params tie-break failed: A={rx05[0]} B={rx05[1]}");
                Assert(Convert.ToInt32(rx05[2]) == 0 && Convert.ToInt32(rx05[3]) == 0 &&
                       Convert.ToInt32(rx05[4]) == 0 && Convert.ToInt32(rx05[5]) == 0,
                    $"X05 0/1-arg params failed: {string.Join(",", rx05)}");

                // WorldX #2: Relaxed single-overload + unique-arity multi-overload fallback (StrictParams=false vs true)
                var wx2 = new Wx2Host();
                env.Global.Set("wx2", wx2);
                var rwx2 = env.DoString(@"
                    local p1 = CS.DiffOracle.Wx2Host.SetPair('lang', 2)
                    local p2 = CS.DiffOracle.Wx2Host.SetPair('extra', 3, 'ignored_tail')
                    local o1 = wx2:OptMethod(nil)
                    local o2 = wx2:OptMethod()
                    local m1 = wx2:SingleMix(nil, '42', '3.5', 1)
                    local m2 = wx2:SingleMix(1, nil, nil, 'Beta')
                    wx2.Mode = 2
                    local modeInt = wx2.Mode
                    wx2.Mode = 'Alpha'
                    local modeStr = wx2.Mode
                    local fi2 = wx2:SetForceInactive(5, nil)
                    local fi3 = wx2:SetForceInactive(5, true, nil)
                    local okAmbig = pcall(function() wx2:Ambig(nil, nil) end)
                    local okBadNum = pcall(function() wx2:OptMethod('not_a_num') end)
                    local okBadMat = pcall(function() wx2.Target = 'non_empty_bad' end)
                    wx2.Target = ''
                    local matIsNil = (wx2.Target == nil)
                    return p1, p2, o1, o2, m1, m2, modeInt == CS.DiffOracle.Wx1Enum.Beta, modeStr == CS.DiffOracle.Wx1Enum.Alpha,
                           fi2, fi3, okAmbig, okBadNum, okBadMat, matIsNil
                ");
                Assert((string)rwx2[0] == "lang=2" && (string)rwx2[1] == "extra=3", $"WorldX #2 number->string/tail trim failed: {rwx2[0]}, {rwx2[1]}");
                Assert(Convert.ToInt32(rwx2[2]) == 7 && Convert.ToInt32(rwx2[3]) == 7, $"WorldX #2 optional default preserved failed: {rwx2[2]}, {rwx2[3]}");
                Assert((string)rwx2[4] == "False:42:3:Alpha" && (string)rwx2[5] == "True:0:0:Beta", $"WorldX #2 SingleMix failed: {rwx2[4]}, {rwx2[5]}");
                Assert((bool)rwx2[6] && (bool)rwx2[7], "WorldX #2 enum setter int/string failed");
                Assert((string)rwx2[8] == "2:5:False" && (string)rwx2[9] == "3:5:True:False", $"WorldX #2 unique-arity multi-overload failed: {rwx2[8]}, {rwx2[9]}");
                Assert(!(bool)rwx2[10], "WorldX #2 ambiguous multi-overload must NOT relax!");
                Assert(!(bool)rwx2[11], "WorldX #2 unparseable string must NOT coerce to int!");
                Assert(!(bool)rwx2[12], "WorldX #2 non-empty string must NOT coerce to UnityEngine.Object!");
                Assert((bool)rwx2[13], "WorldX #2 empty string '' must clear UnityEngine.Object to null!");

                // Under StrictParams = true, ALL 5 relaxed categories must reject!
                env.StrictParams = true;
                var rStrict = env.DoString(@"
                    local ok1 = pcall(function() CS.DiffOracle.Wx2Host.SetPair('lang', 2) end)
                    local ok2 = pcall(function() wx2:OptMethod(nil) end)
                    local ok3 = pcall(function() wx2.Mode = 1 end)
                    local ok4 = pcall(function() wx2:SetForceInactive(5, nil) end)
                    local ok5 = pcall(function() wx2.Target = '' end)
                    return ok1, ok2, ok3, ok4, ok5
                ");
                for (int k = 0; k < 5; ++k)
                    Assert(!(bool)rStrict[k], $"WorldX #2 StrictParams=true did not reject category {k + 1}!");
                env.StrictParams = false;

                // #25: Shared Mono/IL2CPP CallFast for 0-arg static getter & fixed numeric static methods + codecVersion rebind
                PlanA25Host.PropHits = 0;
                var r25 = env.DoString(@"
                    local s = 0
                    for i = 1, 20 do s = s + CS.DiffOracle.PlanA25Host.FastProp end
                    return s, CS.DiffOracle.PlanA25Host.FastAdd(3, 4), CS.DiffOracle.PlanA25Host.FastScale(4.0)
                ");
                Assert(PlanA25Host.PropHits == 20 && Math.Abs(Convert.ToSingle(r25[0]) - 65f) < 1e-4f &&
                       Convert.ToInt32(r25[1]) == 43 && Math.Abs(Convert.ToDouble(r25[2]) - 10.0) < 1e-6,
                    $"#25 CallFast mismatch: hits={PlanA25Host.PropHits} r={string.Join(",", r25)}");
            }

            // #23: Custom IntPtr codec (OverridePushAndGetAndUpdate<IntPtr> + RegisterChecker) & overload cost 7
            using (var env23 = new LuaEnv())
            {
                var tr23 = TranslatorOf(env23);
                var rawL23 = RawL(env23);

                // AD04: Before any custom IntPtr codec is registered, nil -> IntPtr? MUST preserve cost 0
                // so Test(IntPtr?, int) beats Test(string, long) in BOTH declaration orders (strict & loose)!
                foreach (bool strict in new[] { false, true })
                {
                    env23.StrictParams = strict;
                    var r04 = env23.DoString(@"
                        return CS.DiffOracle.Ad04OrderA.Test(nil, 1), CS.DiffOracle.Ad04OrderB.Test(nil, 1)
                    ");
                    Assert((string)r04[0] == "ptr-int" && (string)r04[1] == "ptr-int",
                        $"AD04(strict={strict}) nil->IntPtr? overload order regressed: A={r04[0]} B={r04[1]}");
                }
                env23.StrictParams = false;

                // Default IntPtr must STILL reject string before custom IntPtr codec is installed
                var okDef = env23.DoString("return pcall(function() return CS.DiffOracle.PlanA23Host.LogForLua(1, 'abc', 3) end)")[0];
                Assert(!(bool)okDef, "#23 default IntPtr should reject Lua string before override");

                // OverridePushAndGetAndUpdate<IntPtr> must succeed (no longer blocked by Builtins!)
                tr23.OverridePushAndGetAndUpdate<IntPtr>(
                    (L, p) => LuaAPI.lua_pushlightuserdata(L, p),
                    (IntPtr L, int idx, out IntPtr p) =>
                    {
                        var t = LuaAPI.lua_type(L, idx);
                        if (t == LuaTypes.LUA_TLIGHTUSERDATA || t == LuaTypes.LUA_TUSERDATA)
                            p = LuaAPI.lua_touserdata(L, idx);
                        else if (t == LuaTypes.LUA_TSTRING)
                            p = LuaAPI.lua_tolstring(L, idx, out _);
                        else if (t == LuaTypes.LUA_TTABLE)
                            p = new IntPtr(0x2222);
                        else
                            p = IntPtr.Zero;
                    },
                    (L, idx, p) => { }
                );
                LuaAPI.lua_pushlightuserdata(rawL23, new IntPtr(0x1111));
                LuaAPI.xlua_setglobal(rawL23, "lud23");
                var r23 = env23.DoString(@"
                    local a = CS.DiffOracle.PlanA23Host.LogForLua(2, 'hello_msg', 9)
                    local b = CS.DiffOracle.PlanA23Host.PinPtr({ x = 1 })
                    local c = CS.DiffOracle.PlanA23Host.PinPtr(lud23)
                    local pStr = CS.DiffOracle.PlanA23Host.Pick('abc')
                    local pTbl = CS.DiffOracle.PlanA23Host.Pick({ k = 1 })
                    local pLud = CS.DiffOracle.PlanA23Host.Pick(lud23)
                    return a, b, c, pStr, pTbl, pLud
                ");
                Assert((string)r23[0] == "2:ok:9", "#23 LogForLua(string -> IntPtr) failed: " + r23[0]);
                Assert(Convert.ToInt64(r23[1]) == 0x2222, "#23 PinPtr(table -> IntPtr) failed: " + r23[1]);
                Assert(Convert.ToInt64(r23[2]) == 0x1111, "#23 PinPtr(lightuserdata -> IntPtr) failed: " + r23[2]);
                Assert((string)r23[3] == "string:abc", "#23 IntPtr stole (string) overload! got: " + r23[3]);
                Assert((string)r23[4] == "table:ok", "#23 IntPtr stole (LuaTable) overload! got: " + r23[4]);
                Assert((string)r23[5] == "intptr:" + 0x1111, "#23 lightuserdata did not pick (IntPtr) overload! got: " + r23[5]);

                // RegisterChecker(typeof(IntPtr), ...) takes explicit control & rebinds existing MethodWraps
                tr23.RegisterChecker(typeof(IntPtr), (L, idx) => LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TLIGHTUSERDATA);
                var okCustomChk = env23.DoString("return pcall(function() return CS.DiffOracle.PlanA23Host.PinPtr({ x = 1 }) end)")[0];
                Assert(!(bool)okCustomChk, "#23 RegisterChecker(typeof(IntPtr)) did not rebind existing MethodWrap!");

                // AD05: OverridePushAndGetAndUpdate<IntPtr> custom pusher MUST run on direct return, Echo,
                // out IntPtr, boxed object return, Global.Set<IntPtr>, AND Global.Set<object>!
                using (var env05 = new LuaEnv())
                {
                    var tr05 = TranslatorOf(env05);
                    int pushHits = 0;
                    int getHits = 0;
                    tr05.OverridePushAndGetAndUpdate<IntPtr>(
                        (L, p) => { ++pushHits; LuaAPI.lua_pushstring(L, "mapped" + p.ToInt64()); },
                        (IntPtr L, int idx, out IntPtr p) => { ++getHits; p = new IntPtr(19); },
                        (L, idx, p) => { }
                    );
                    env05.Global.Set<string, IntPtr>("gp1", new IntPtr(11));
                    env05.Global.Set<string, object>("gp2", new IntPtr(12));
                    var r05 = env05.DoString(@"
                        local d = CS.DiffOracle.PlanA23Host.DirectPtr()
                        local e = CS.DiffOracle.PlanA23Host.EchoPtr('in')
                        local o = CS.DiffOracle.PlanA23Host.OutPtr()
                        local b = CS.DiffOracle.PlanA23Host.BoxedPtr()
                        return d, e, o, b, gp1, gp2
                    ");
                    Assert((string)r05[0] == "mapped19" && (string)r05[1] == "mapped19" &&
                           (string)r05[2] == "mapped19" && (string)r05[3] == "mapped19" &&
                           (string)r05[4] == "mapped11" && (string)r05[5] == "mapped12",
                        $"AD05 custom IntPtr push bypassed! got: {string.Join(",", r05)}");
                    Assert(pushHits == 6 && getHits == 1,
                        $"AD05 custom IntPtr hit counts mismatch: pushHits={pushHits} getHits={getHits}");
                }
            }

            // #24: IsTableLikeUserdata predicate + ObjectCasters (Array, List, Dictionary, Struct) via xlua_objlen + xlua_pgettable + __pairs
            using (var env24 = new LuaEnv())
            {
                var tr24 = TranslatorOf(env24);
                var rawL24 = RawL(env24);
                // Helper to create a non-C# LUA_TUSERDATA (mock BddData proxy) from Lua
                Action<string, string> makeBddProxy = (globalName, luaSetup) =>
                {
                    int top0 = LuaAPI.lua_gettop(rawL24);
                    lua_newuserdata(rawL24, new UIntPtr(16));
                    LuaAPI.xlua_setglobal(rawL24, globalName);
                    LuaAPI.lua_settop(rawL24, top0);
                    env24.DoString(luaSetup);
                };
                makeBddProxy("bddPts", @"
                    local backing = { 1.5, 2.5, 6.0 }
                    debug.setmetatable(bddPts, {
                        _BddData_ = true,
                        __len = function() return #backing end,
                        __index = function(_, k) return backing[k] end,
                    })
                ");
                makeBddProxy("bddPos", @"
                    local backing = { x = 10.0, y = 20.0, z = 30.0 }
                    debug.setmetatable(bddPos, {
                        _BddData_ = true,
                        __index = function(_, k) return backing[k] end,
                    })
                ");
                makeBddProxy("bddList", @"
                    local backing = { 10, 20, 30, 40 }
                    debug.setmetatable(bddList, {
                        _BddData_ = true,
                        __len = function() return #backing end,
                        __index = function(_, k) return backing[k] end,
                    })
                ");
                makeBddProxy("bddDict", @"
                    local backing = { alpha = 1, beta = 2 }
                    debug.setmetatable(bddDict, {
                        _BddData_ = true,
                        __index = function(_, k) return backing[k] end,
                        __pairs = function() return next, backing, nil end,
                    })
                ");
                makeBddProxy("bddIntDict", @"
                    local backing = { 7, 9 }
                    debug.setmetatable(bddIntDict, {
                        _BddData_ = true,
                        __len = function() return #backing end,
                        __index = function(_, k) return backing[k] end,
                    })
                ");

                // With IsTableLikeUserdata == null (default), non-C# userdata must be rejected!
                var okNoPred = env24.DoString("return pcall(function() return CS.DiffOracle.PlanA24Host.SumList(bddList) end)")[0];
                Assert(!(bool)okNoPred, "#24 default (IsTableLikeUserdata == null) must reject non-C# userdata!");

                // Install host predicate recognizing _BddData_ == true
                tr24.IsTableLikeUserdata = (L, idx, targetType) =>
                {
                    if (LuaAPI.lua_getmetatable(L, idx) == 0) return false;
                    LuaAPI.xlua_pushasciistring(L, "_BddData_");
                    LuaAPI.lua_rawget(L, -2);
                    bool hit = LuaAPI.lua_toboolean(L, -1);
                    LuaAPI.lua_pop(L, 2);
                    return hit;
                };

                int topBefore24 = LuaAPI.lua_gettop(rawL24);
                var r24 = env24.DoString(@"
                    local poly = CS.DiffOracle.PlanA24Host.AddPolygon(1, 2, bddPos, 4.0, bddPts, true)
                    local listSum = CS.DiffOracle.PlanA24Host.SumList(bddList)
                    local dictSum = CS.DiffOracle.PlanA24Host.SumDict(bddDict)
                    local intDictSum = CS.DiffOracle.PlanA24Host.SumIntDict(bddIntDict)
                    return poly, listSum, dictSum, intDictSum
                ");
                Assert(LuaAPI.lua_gettop(rawL24) == topBefore24, "#24 Lua stack leaked after table-like userdata casts!");
                // poly = 1 + 2 + (10+20+30) + 4 + 1 + (1.5+2.5+6.0) = 78.0
                Assert(Math.Abs(Convert.ToSingle(r24[0]) - 78.0f) < 1e-4f, "#24 AddPolygon(BddData struct + float[]) failed: " + r24[0]);
                // listSum = 10+20+30+40 = 100
                Assert(Convert.ToInt32(r24[1]) == 100, "#24 SumList(BddData -> List<int>) failed: " + r24[1]);
                // dictSum = (5*10+1) + (4*10+2) = 51 + 42 = 93
                Assert(Convert.ToInt32(r24[2]) == 93, "#24 SumDict(BddData __pairs -> Dictionary<string,int>) failed: " + r24[2]);
                // intDictSum = (1*100+7) + (2*100+9) = 107 + 209 = 316
                Assert(Convert.ToInt32(r24[3]) == 316, "#24 SumIntDict(BddData __len -> Dictionary<int,int>) failed: " + r24[3]);

                // AD06: table-like userdata proxy as byte[] (standalone, inside Dictionary<string, byte[]>, and Global.Get<byte[]>)
                makeBddProxy("bddBytes", @"
                    local backing = { 11, 22, 33 }
                    debug.setmetatable(bddBytes, {
                        _BddData_ = true,
                        __len = function() return #backing end,
                        __index = function(_, k)
                            assert(math.type(k) == 'integer', 'AD08 integer expected on byte[]')
                            return backing[k]
                        end,
                    })
                ");
                var r06 = env24.DoString(@"
                    local b1 = CS.DiffOracle.PlanA24Host.SumBytes(bddBytes)
                    local b2 = CS.DiffOracle.PlanA24Host.CheckByteMap({ payload = bddBytes })
                    local b3 = CS.DiffOracle.PlanA24Host.CheckByteMap({ payload = 'ab' })
                    return b1, b2, b3
                ");
                Assert(Convert.ToInt32(r06[0]) == 112233, "AD06 SumBytes(table-like) failed: " + r06[0]);
                Assert((string)r06[1] == "count=1:11,22,33", "AD06 Dictionary<string,byte[]> dropped/corrupted entry: " + r06[1]);
                Assert((string)r06[2] == "count=1:97,98", "AD06 binary string byte[] fast-path regressed: " + r06[2]);
                byte[] gotBytes = env24.Global.Get<byte[]>("bddBytes");
                Assert(gotBytes != null && gotBytes.Length == 3 && gotBytes[0] == 11 && gotBytes[1] == 22 && gotBytes[2] == 33,
                    "AD06 Global.Get<byte[]>(table-like) failed!");

                // AD07: Callable table __pairs factory (__call) must be honored when casting to IDictionary
                makeBddProxy("bddCallablePairs", @"
                    local factory = setmetatable({}, {
                        __call = function() return next, { a = 1, b = 2 }, nil end
                    })
                    debug.setmetatable(bddCallablePairs, {
                        _BddData_ = true,
                        __pairs = factory,
                        __len = function() return 0 end,
                    })
                ");
                var r07 = env24.DoString("return CS.DiffOracle.PlanA24Host.SumDict(bddCallablePairs)")[0];
                // (len("a")*10+1) + (len("b")*10+2) = 11 + 12 = 23
                Assert(Convert.ToInt32(r07) == 23, "AD07 callable __pairs factory ignored! got: " + r07);

                // AD08: Sequence indices for Array, List<int>, and Dictionary<int,int> fallback MUST be Lua integers!
                makeBddProxy("bddStrictInt", @"
                    debug.setmetatable(bddStrictInt, {
                        _BddData_ = true,
                        __len = function() return 2 end,
                        __index = function(_, k)
                            assert(math.type(k) == 'integer', 'integer expected')
                            return k
                        end,
                    })
                ");
                var r08 = env24.DoString(@"
                    return CS.DiffOracle.PlanA24Host.SumIntArray(bddStrictInt),
                           CS.DiffOracle.PlanA24Host.SumList(bddStrictInt),
                           CS.DiffOracle.PlanA24Host.SumIntDict(bddStrictInt)
                ");
                Assert(Convert.ToInt32(r08[0]) == 3 && Convert.ToInt32(r08[1]) == 3 && Convert.ToInt32(r08[2]) == 303,
                    $"AD08 integer index assertion failed: {string.Join(",", r08)}");

                // Supplementary note: GCOptimize-style RegisterPushAndGetAndUpdate struct reader that rejects foreign
                // userdata must NOT block IsTableLikeUserdata field mapping (while plain Lua tables still use custom reader!)
                int gcOptTableHits = 0;
                tr24.RegisterPushAndGetAndUpdate<PlanA24GCOptStruct>(
                    (L, v) => LuaAPI.lua_newtable(L),
                    (IntPtr L, int idx, out PlanA24GCOptStruct v) =>
                    {
                        LuaTypes lt = LuaAPI.lua_type(L, idx);
                        if (lt == LuaTypes.LUA_TUSERDATA)
                            throw new Exception("invalid userdata for PlanA24GCOptStruct");
                        ++gcOptTableHits;
                        LuaAPI.xlua_pushasciistring(L, "x");
                        LuaAPI.lua_rawget(L, idx > 0 ? idx : LuaAPI.lua_gettop(L) + idx);
                        int vx = LuaAPI.xlua_tointeger(L, -1);
                        LuaAPI.lua_pop(L, 1);
                        LuaAPI.xlua_pushasciistring(L, "y");
                        LuaAPI.lua_rawget(L, idx > 0 ? idx : LuaAPI.lua_gettop(L) + idx);
                        int vy = LuaAPI.xlua_tointeger(L, -1);
                        LuaAPI.lua_pop(L, 1);
                        v = new PlanA24GCOptStruct { x = vx, y = vy };
                    },
                    (L, idx, v) => { }
                );
                makeBddProxy("bddStruct2", @"
                    local backing = { x = 2, y = 3 }
                    debug.setmetatable(bddStruct2, {
                        _BddData_ = true,
                        __index = function(_, k) return backing[k] end,
                    })
                ");
                var rSup = env24.DoString(@"
                    return CS.DiffOracle.PlanA24Host.SumGCOpt({ x = 2, y = 3 }),
                           CS.DiffOracle.PlanA24Host.SumGCOpt(bddStruct2)
                ");
                Assert(Convert.ToInt32(rSup[0]) == 5 && Convert.ToInt32(rSup[1]) == 5 && gcOptTableHits == 1,
                    $"Struct isTableLike vs TryCustomGet priority mismatch: r={string.Join(",", rSup)} hits={gcOptTableHits}");
            }

            // #25 codecVersion invalidation check on CallFast numeric static method
            using (var env25 = new LuaEnv())
            {
                var tr25 = TranslatorOf(env25);
                var vBefore = env25.DoString("return CS.DiffOracle.PlanA25Host.FastAdd(1, 2)")[0];
                Assert(Convert.ToInt32(vBefore) == 21, "#25 pre-caster FastAdd failed");
                tr25.RegisterCaster<int>((IntPtr L, int idx, out int v) => { v = LuaAPI.xlua_tointeger(L, idx) + 1; });
                var vAfter = env25.DoString("return CS.DiffOracle.PlanA25Host.FastAdd(1, 2)")[0];
                // (1+1) + (2+1)*10 = 32
                Assert(Convert.ToInt32(vAfter) == 32, "#25 CallFast failed to rebind after RegisterCaster<int>! got: " + vAfter);

                // #34: Expanded CallFast (instance 0-arg, bool, string, numeric, and static Vector3) +
                // loose fallback, bad receiver error, and dynamic RegisterCaster/RegisterChecker rebind!
                var inst34 = new CallFast34Inst();
                env25.Global.Set("i34", inst34);
                var r34 = env25.DoString(@"
                    local f0 = i34.Flag
                    i34:SetFlag(false)
                    local f1 = i34.Flag
                    i34:SetFlag(nil) -- loose coercion fallback
                    local f2 = i34.Flag
                    local s1 = i34:StrLen('hello')
                    local s2 = i34:StrLen(nil)
                    local s3 = i34:StrLen(1234) -- loose number->string fallback
                    local n1 = i34:Sum3(1.0, 2.0, 3.0)
                    local d1 = CS.DiffOracle.CallFast34Inst.VecDot({ x = 1, y = 2, z = 3 }, { x = 4, y = 5, z = 6 })
                    local badOk = pcall(function() return CS.DiffOracle.CallFast34Inst.SetFlag(nil, true) end)
                    return f0, f1, f2, s1, s2, s3, n1, d1, badOk
                ");
                Assert((bool)r34[0] == true && (bool)r34[1] == false && (bool)r34[2] == false &&
                       Convert.ToInt32(r34[3]) == 5 && Convert.ToInt32(r34[4]) == -1 && Convert.ToInt32(r34[5]) == 4 &&
                       Math.Abs(Convert.ToSingle(r34[6]) - 14f) < 1e-4f &&
                       Math.Abs(Convert.ToSingle(r34[7]) - 32f) < 1e-4f && !(bool)r34[8],
                    $"#34 CallFast expanded paths mismatch: {string.Join(",", r34)}");
                // AE02: Instance CallFast with explicit same-type receiver, detached method proxy across
                // two instances, wrong-type receiver rejection, and reentrant state mutation.
                var inst34b = new CallFast34Inst { Flag = true };
                env25.Global.Set("i34b", inst34b);
                var ae02 = env25.DoString(@"
                    local setFn = i34.SetFlag
                    local strFn = i34.StrLen
                    local sumFn = i34.Sum3
                    setFn(i34, true)
                    setFn(i34b, false)
                    local a1, b1 = i34.Flag, i34b.Flag
                    i34.SetFlag(i34b, true)
                    local b2 = i34b.Flag
                    local sl = strFn(i34b, 'abcdef')
                    local sm = sumFn(i34b, 2.0, 3.0, 4.0)
                    local bad1 = pcall(function() return setFn('wrong', true) end)
                    local bad2 = pcall(function() return sumFn({}, 1, 2, 3) end)
                    local bad3 = pcall(function() return strFn(123, 'hi') end)
                    return a1, b1, b2, sl, sm, bad1, bad2, bad3
                ");
                Assert((bool)ae02[0] == true && (bool)ae02[1] == false && (bool)ae02[2] == true &&
                       Convert.ToInt32(ae02[3]) == 6 && Math.Abs(Convert.ToSingle(ae02[4]) - 20f) < 1e-4f &&
                       !(bool)ae02[5] && !(bool)ae02[6] && !(bool)ae02[7],
                    $"AE02 instance CallFast receiver/proxy check failed: {string.Join(",", ae02)}");
                // Dynamic RegisterCaster<bool> must rebind OneBool CallFast!
                tr25.RegisterCaster<bool>((IntPtr L, int idx, out bool b) => { b = !LuaAPI.lua_toboolean(L, idx); });
                env25.DoString("i34:SetFlag(false)");
                Assert(inst34.Flag == true, "#34 CallFast OneBool failed to rebind after RegisterCaster<bool>!");
                // Dynamic RegisterChecker(typeof(Vector3)) must rebind DirectChecked CallFast!
                tr25.RegisterChecker(typeof(Vector3), (L, idx) => false);
                var okVecChk = env25.DoString("return pcall(function() return CS.DiffOracle.CallFast34Inst.VecDot({ x = 1 }, { x = 2 }) end)")[0];
                Assert(!(bool)okVecChk, "#34 CallFast DirectChecked bypassed RegisterChecker(typeof(Vector3))!");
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

            // X08: Plain method named get_status() on inherited interface must NOT be skipped by CodeEmit
            var t08 = env.DoString("return { get_status = function(self) return 42 end, Prop = 7 }")[0] as LuaTable;
            var child08 = t08.Cast<IX08Child>();
            t08.Dispose();
            Assert(child08.get_status() == 42 && child08.Prop == 7,
                $"X08 CodeEmit plain get_status() failed: status={child08.get_status()} prop={child08.Prop}");
            ((IDisposable)child08).Dispose();

            // X03: Dynamic delegate and interface bridge MUST respect RegisterCaster<int> BOTH post-emit and pre-emit!
            var fn03 = env.DoString("return function(x) return 42 end")[0] as LuaFunction;
            var del03 = fn03.Cast<X03ValueFn>();
            var t03 = env.DoString("return { ReadStatus = function(self) return 42 end }")[0] as LuaTable;
            var ifacePre = t03.Cast<IX03Reader>();
            Assert(del03(1) == 42 && ifacePre.ReadStatus() == 42, "X03 baseline before RegisterCaster<int> failed");
            TranslatorOf(env).RegisterCaster<int>((IntPtr L, int idx, out int v) => { v = 99; });
            // Post-emit check (types already emitted BEFORE RegisterCaster<int>)
            Assert(fn03.Func<int, int>(1) == 99, "X03 LuaFunction.Func baseline failed");
            Assert(del03(1) == 99, "X03 post-emit dynamic delegate bypassed RegisterCaster<int>: got " + del03(1));
            Assert(ifacePre.ReadStatus() == 99, "X03 post-emit dynamic interface bypassed RegisterCaster<int>: got " + ifacePre.ReadStatus());
            // Pre-emit check (new interface type emitted AFTER RegisterCaster<int>)
            var ifacePost = t03.Cast<IX03ReaderPost>();
            Assert(ifacePost.ReadStatus() == 99, "X03 pre-emit dynamic interface bypassed RegisterCaster<int>: got " + ifacePost.ReadStatus());
            ((IDisposable)ifacePre).Dispose();
            ((IDisposable)ifacePost).Dispose();
            t03.Dispose();
            fn03.Dispose();

            Assert(LuaAPI.lua_gettop(RawL(env)) == top0, "V04/W10/X03/X08 CodeEmit leaked Lua stack");
        }

        static void RunOracle3_CodeEmitV04(string tplDir)
        {
            var env = new LuaEnv();
            ExecCodeEmitV04(env);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            env.Dispose();

            // X04 + X09: Live execution of TemplateEngine on ACTUAL LuaInterfaceBridge.tpl.txt on .NET 6 RuntimePropertyInfo
            if (!string.IsNullOrEmpty(tplDir))
            {
                using (var tplEnv = new LuaEnv())
                {
                    string commonLua = File.ReadAllText(Path.Combine(tplDir, "TemplateCommon.lua.txt"), Encoding.UTF8);
                    string bridgeTpl = File.ReadAllText(Path.Combine(tplDir, "LuaInterfaceBridge.tpl.txt"), Encoding.UTF8);
                    tplEnv.AddLoader((ref string fp) => fp == "TemplateCommon" ? Encoding.UTF8.GetBytes(commonLua) : null);
                    tplEnv.Global.Set("_emptyTypes", new List<Type>());
                    tplEnv.DoString("require('TemplateCommon'); SetXLuaClasses(_emptyTypes); SetGenPushAndUpdateTypes(_emptyTypes)");
                    var fn = XLua.TemplateEngine.LuaTemplate.Compile(tplEnv, bridgeTpl);
                    var data = tplEnv.NewTable();
                    var meta = tplEnv.NewTable();
                    meta.Set("__index", tplEnv.Global);
                    data.SetMetaTable(meta);
                    meta.Dispose();
                    var ifaceType = typeof(IX0409Grid);
                    var props = ifaceType.GetProperties();
                    var indexers = new List<PropertyInfo>();
                    var regularProps = new List<PropertyInfo>();
                    foreach (var p in props)
                    {
                        if (p.GetIndexParameters().Length > 0) indexers.Add(p);
                        else regularProps.Add(p);
                    }
                    var methods = new List<MethodInfo>();
                    foreach (var m in ifaceType.GetMethods())
                        if (!m.IsSpecialName) methods.Add(m);
                    data.Set("type", ifaceType);
                    data.Set("methods", methods);
                    data.Set("propertys", regularProps);
                    data.Set("events", new List<EventInfo>());
                    data.Set("indexers", indexers);
                    string rendered = XLua.TemplateEngine.LuaTemplate.Execute(fn, data);
                    data.Dispose();
                    fn.Dispose();
                    Assert(rendered.Contains("int DiffOracle.IX0409Grid.this[int row, int @class]"),
                        "X04/X09 rendered indexer decl missing @class:\n" + rendered);
                    Assert(rendered.Contains("LuaAPI.xlua_pushinteger(L, @class);"),
                        "X04/X09 rendered indexer body missing @class push:\n" + rendered);
                    Assert(rendered.Contains("int DiffOracle.IX0409Grid.Run(int @class, int @params)"),
                        "X09 rendered method decl missing @class/@params:\n" + rendered);
                    Assert(!rendered.Contains("int class") && !rendered.Contains("(L, class)"),
                        "X09 rendered template leaked unescaped keyword `class`:\n" + rendered);
                }
            }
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

            // X10: Inner failed delay loader must NOT roll back objects belonging to outer still-loading registration,
            // while outer failure MUST still roll them back cleanly!
            using (var env = new LuaEnv())
            {
                var tr = TranslatorOf(env);
                var outerInst = new X10Outer();
                tr.DelayWrapLoader(typeof(X10Inner), L =>
                {
                    env.Global.Set("x10a", outerInst);
                    throw new InvalidOperationException("intentional inner X10 failure");
                });
                tr.DelayWrapLoader(typeof(X10Outer), L =>
                {
                    Utils.ReflectionWrap(L, typeof(X10Outer), false);
                    try { tr.GetTypeId(L, typeof(X10Inner)); }
                    catch (InvalidOperationException) { }
                });
                tr.GetTypeId(RawL(env), typeof(X10Outer));
                env.Global.Set("x10b", outerInst);
                var rx10 = env.DoString("local d = { [x10a] = 42 }; return rawequal(x10a, x10b), d[x10b]");
                Assert((bool)rx10[0] && Convert.ToInt32(rx10[1]) == 42,
                    $"X10 inner failure rolled back outer still-loading instance: eq={rx10[0]} val={rx10[1]}");

                // Contrast: when outer ALSO fails, outer's rollback MUST still clean up outerInst!
                var outerFailInst = new X10OuterFail();
                int failLoads = 0;
                tr.DelayWrapLoader(typeof(X10InnerFail), L =>
                {
                    env.Global.Set("x10fa", outerFailInst);
                    throw new InvalidOperationException("inner boom");
                });
                tr.DelayWrapLoader(typeof(X10OuterFail), L =>
                {
                    ++failLoads;
                    if (failLoads == 1)
                    {
                        tr.GetTypeId(L, typeof(X10InnerFail)); // uncaught -> propagates out of outer!
                    }
                    Utils.ReflectionWrap(L, typeof(X10OuterFail), false);
                });
                bool threwOuter = false;
                try { tr.GetTypeId(RawL(env), typeof(X10OuterFail)); }
                catch (InvalidOperationException) { threwOuter = true; }
                Assert(threwOuter && failLoads == 1, "X10 outer failure did not propagate");
                env.Global.Set("x10fb", outerFailInst);
                Assert(failLoads == 2, "X10 outer retry did not re-enter loader");
                var rx10f = env.DoString("return rawequal(x10fa, x10fb), x10fb.Id");
                Assert(!(bool)rx10f[0] && Convert.ToInt32(rx10f[1]) == 30, "X10 outer failure did not roll back stale userdata!");
            }

            // WorldX #7: Opt-in Dispose(true, true) and translator.ClearDelegateBridges() clean up residual callbacks
            // while default Dispose() stays strict!
            {
                var env7a = new LuaEnv();
                var fn7a = env7a.DoString("return function() end")[0] as LuaFunction;
                Action held7a = fn7a.Cast<Action>();
                fn7a.Dispose();
                bool strictThrew = false;
                try { env7a.Dispose(); }
                catch (InvalidOperationException) { strictThrew = true; }
                Assert(strictThrew, "WorldX #7 default Dispose() must stay strict!");
                env7a.Dispose(true, true);
                bool disposedCallThrew = false;
                try { held7a(); }
                catch (ObjectDisposedException) { disposedCallThrew = true; }
                Assert(disposedCallThrew, "WorldX #7 calling cleared delegate after Dispose(true, true) must throw ObjectDisposedException!");
                GC.KeepAlive(held7a);

                var env7b = new LuaEnv();
                var fn7b = env7b.DoString("return function() end")[0] as LuaFunction;
                Action held7b = fn7b.Cast<Action>();
                fn7b.Dispose();
                TranslatorOf(env7b).ClearDelegateBridges();
                env7b.Dispose();
                GC.KeepAlive(held7b);

                // 0.2.28 P0 #4: Unified ThrowOnUntrackedDelegatesOnDispose = false allows `using`/Dispose()
                // to detach events BEFORE clearing delegate bridges, close L, clear _G, and avoid full-VM leak!
                var evPub = new V06DerivedPub();
                Action heldP0 = null;
                LuaEnv envP0 = null;
                using (envP0 = new LuaEnv { ThrowOnUntrackedDelegatesOnDispose = false, MaxCheckPerTick = 50 })
                {
                    Assert(envP0.MaxCheckPerTick == 50, "0.2.28 MaxCheckPerTick getter/setter mismatch!");
                    envP0.MaxCheckPerTick = 0;
                    Assert(envP0.MaxCheckPerTick == 1, "0.2.28 MaxCheckPerTick must clamp < 1 to 1!");
                    envP0.Global.Set("evPub", evPub);
                    envP0.DoString("evPub:Ready('+', function(v) end)");
                    var fnP0 = envP0.DoString("return function() end")[0] as LuaFunction;
                    heldP0 = fnP0.Cast<Action>();
                    fnP0.Dispose();
                    // Also exercise xlua.trim_ic / xlua.freeze / xlua.is_frozen / xlua.freeze_batch / xlua.freeze_protos across all 3 engines
                    var memRes = envP0.DoString(@"
                        local t = { k = 42, s = '0123456789012345678901234567890123456789_long_const_value' }
                        assert(xlua.is_frozen(t) == false)
                        local ret, nf = xlua.freeze(t, true)
                        assert(ret == t and t.k == 42)
                        local b1, b2 = { a = 1, b = 2, c = 3 }, { x = 10, y = 20, z = 30 }
                        local bf, bfix = xlua.freeze_batch({ b1, b2 }, true)
                        assert(b1.c == 3 and b2.z == 30)
                        local fp, fb = xlua.trim_ic()
                        local pf = xlua.freeze_protos()
                        return fp >= 0 and fb >= 0 and pf >= 0 and nf >= 0 and bf >= 0 and bfix >= 0
                    ");
                    Assert((bool)memRes[0], "0.2.29 xlua memory APIs failed!");
                }
                Assert(envP0.Global == null, "0.2.28 P0 #4 Dispose must clear _G to null!");
                Assert(evPub.RemoveCalls >= 1, "0.2.28 P0 #4 Dispose must DetachEvents() before ClearDelegateBridges()!");
                bool p0DisposedThrew = false;
                try { heldP0(); }
                catch (ObjectDisposedException) { p0DisposedThrew = true; }
                Assert(p0DisposedThrew, "0.2.28 P0 #4 calling cleared delegate after ThrowOnUntrackedDelegatesOnDispose=false must throw ObjectDisposedException!");
                GC.KeepAlive(heldP0);

                // Z01: Default strict Dispose() with 0 external C# delegates + throwing __gc finalizer
                // MUST still close rawL, clear _G, unregister ObjectTranslatorPool, preserve LuaException,
                // and make 2nd Dispose() idempotent!
                foreach (bool strictMode in new[] { true, false })
                {
                    var envZ01 = new LuaEnv { ThrowOnUntrackedDelegatesOnDispose = strictMode };
                    IntPtr savedL = RawLField(envZ01);
                    Assert(savedL != IntPtr.Zero && ObjectTranslatorPool.Instance.Find(savedL) != null, "Z01 setup failed");
                    envZ01.DoString(@"
                        collectgarbage('stop')
                        local mt = { __gc = function() error('cleanup failed') end }
                        local tmp = setmetatable({}, mt)
                    ");
                    LuaException caught = null;
                    try { envZ01.Dispose(); }
                    catch (LuaException ex) { caught = ex; }
                    Assert(caught != null && caught.Message.Contains("cleanup failed"),
                        $"Z01(strict={strictMode}) expected LuaException('cleanup failed'), got {caught}");
                    Assert(RawLField(envZ01) == IntPtr.Zero, $"Z01(strict={strictMode}) leaked rawL!");
                    Assert(envZ01.Global == null, $"Z01(strict={strictMode}) did not clear Global!");
                    Assert(ObjectTranslatorPool.Instance.Find(savedL) == null, $"Z01(strict={strictMode}) leaked ObjectTranslatorPool entry!");
                    envZ01.Dispose(); // Idempotent 2nd Dispose must not throw!

                    // Normal non-throwing __gc closes cleanly in both modes
                    var envNorm = new LuaEnv { ThrowOnUntrackedDelegatesOnDispose = strictMode };
                    IntPtr normL = RawLField(envNorm);
                    envNorm.DoString("collectgarbage('stop'); local tmp = setmetatable({}, { __gc = function() end })");
                    envNorm.Dispose();
                    Assert(RawLField(envNorm) == IntPtr.Zero && envNorm.Global == null && ObjectTranslatorPool.Instance.Find(normL) == null,
                        $"Z01 normal __gc(strict={strictMode}) did not close cleanly!");
                }

                // Z02: Custom List<Action<int>> event throwing in remove (before OR after removal)
                // must preserve original 'ev failed' exception (never masked by generic callback error!).
                {
                    // Case 2a: ThrowAfter = false, default strict mode -> preserves 'ev failed', listener stays (1),
                    // remove called once, VM stays open for retry until listener cleared.
                    var pub2a = new Z02ListEventPub { ThrowAfter = false };
                    var env2a = new LuaEnv();
                    env2a.Global.Set("p", pub2a);
                    env2a.DoString("p:Changed('+', function(x) end)");
                    Exception caught2a = null;
                    try { env2a.Dispose(); }
                    catch (Exception ex) { caught2a = ex; }
                    Assert(caught2a is InvalidOperationException && caught2a.InnerException != null &&
                           caught2a.InnerException.Message == "ev failed",
                        $"Z02a expected original 'ev failed' InnerException, got: {caught2a}");
                    Assert(pub2a.RemoveCalls == 1 && pub2a.ListenerCount == 1,
                        $"Z02a expected RemoveCalls=1 ListenerCount=1, got {pub2a.RemoveCalls}/{pub2a.ListenerCount}");
                    Assert(caught2a.Data["XZLua.DisposeCleanupException"] is InvalidOperationException,
                        "Z02a expected secondary cleanup exception attached in Data!");
                    Assert(RawLField(env2a) != IntPtr.Zero, "Z02a strict mode should stay open while publisher holds callback!");
                    pub2a.ClearAll();
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    env2a.Dispose(); // Retry closes cleanly!
                    Assert(RawLField(env2a) == IntPtr.Zero && env2a.Global == null, "Z02a retry Dispose failed to close VM!");

                    // Case 2b: ThrowAfter = true, default strict mode -> preserves 'ev failed', listener removed (0),
                    // remove called once, AND closes VM cleanly!
                    var pub2b = new Z02ListEventPub { ThrowAfter = true };
                    var env2b = new LuaEnv();
                    env2b.Global.Set("p", pub2b);
                    env2b.DoString("p:Changed('+', function(x) end)");
                    Exception caught2b = null;
                    try { env2b.Dispose(); }
                    catch (Exception ex) { caught2b = ex; }
                    Assert(caught2b is InvalidOperationException && caught2b.InnerException != null &&
                           caught2b.InnerException.Message == "ev failed",
                        $"Z02b expected original 'ev failed' InnerException, got: {caught2b}");
                    Assert(pub2b.RemoveCalls == 1 && pub2b.ListenerCount == 0,
                        $"Z02b expected RemoveCalls=1 ListenerCount=0, got {pub2b.RemoveCalls}/{pub2b.ListenerCount}");
                    Assert(RawLField(env2b) == IntPtr.Zero && env2b.Global == null, "Z02b should close VM when no callback remains!");

                    // Case 2c: ThrowAfter = false, relaxed mode -> preserves 'ev failed', remove called once, AND closes VM!
                    var pub2c = new Z02ListEventPub { ThrowAfter = false };
                    var env2c = new LuaEnv { ThrowOnUntrackedDelegatesOnDispose = false };
                    env2c.Global.Set("p", pub2c);
                    env2c.DoString("p:Changed('+', function(x) end)");
                    Exception caught2c = null;
                    try { env2c.Dispose(); }
                    catch (Exception ex) { caught2c = ex; }
                    Assert(caught2c is InvalidOperationException && caught2c.InnerException != null &&
                           caught2c.InnerException.Message == "ev failed",
                        $"Z02c expected original 'ev failed' InnerException, got: {caught2c}");
                    Assert(pub2c.RemoveCalls == 1, $"Z02c expected RemoveCalls=1, got {pub2c.RemoveCalls}");
                    Assert(RawLField(env2c) == IntPtr.Zero && env2c.Global == null, "Z02c relaxed mode must close VM!");

                    // AA01a: Consecutive __gc throw + event remove throw (ThrowAfter = true -> 0 listeners remain):
                    // FIRST Dispose() must still close rawL, clear Global, unregister ObjectTranslatorPool,
                    // preserve LuaException('gc failed'), and attach 'ev failed' in Data!
                    var pubAA1a = new Z02ListEventPub { ThrowAfter = true };
                    var envAA1a = new LuaEnv();
                    IntPtr savedAA1a = RawLField(envAA1a);
                    envAA1a.Global.Set("p", pubAA1a);
                    envAA1a.DoString(@"
                        p:Changed('+', function(x) end)
                        collectgarbage('stop')
                        local t = setmetatable({}, { __gc = function() error('gc failed') end })
                    ");
                    LuaException caughtAA1a = null;
                    try { envAA1a.Dispose(); }
                    catch (LuaException ex) { caughtAA1a = ex; }
                    Assert(caughtAA1a != null && caughtAA1a.Message.Contains("gc failed"),
                        $"AA01a expected primary LuaException('gc failed'), got: {caughtAA1a}");
                    var secAA1a = caughtAA1a.Data["XZLua.DisposeCleanupException"] as Exception;
                    Assert(secAA1a != null && secAA1a.InnerException != null && secAA1a.InnerException.Message == "ev failed",
                        $"AA01a expected 'ev failed' in DisposeCleanupException, got: {secAA1a}");
                    Assert(pubAA1a.RemoveCalls == 1 && pubAA1a.ListenerCount == 0,
                        $"AA01a expected RemoveCalls=1 ListenerCount=0, got {pubAA1a.RemoveCalls}/{pubAA1a.ListenerCount}");
                    Assert(RawLField(envAA1a) == IntPtr.Zero && envAA1a.Global == null &&
                           ObjectTranslatorPool.Instance.Find(savedAA1a) == null,
                        "AA01a FIRST Dispose() must close VM when no external callback remains!");
                    envAA1a.Dispose(); // Idempotent 2nd Dispose
                    Assert(pubAA1a.RemoveCalls == 1, "AA01a 2nd Dispose must not call remove again!");

                    // AA01b: Consecutive __gc throw + event remove throw (ThrowAfter = false -> listener STILL held):
                    // Strict mode preserves primary 'gc failed', records BOTH secondary errors in AggregateException,
                    // keeps VM open for retry, and closes cleanly once listener is cleared!
                    var pubAA1b = new Z02ListEventPub { ThrowAfter = false };
                    var envAA1b = new LuaEnv();
                    envAA1b.Global.Set("p", pubAA1b);
                    envAA1b.DoString(@"
                        p:Changed('+', function(x) end)
                        collectgarbage('stop')
                        local t = setmetatable({}, { __gc = function() error('gc failed') end })
                    ");
                    LuaException caughtAA1b = null;
                    try { envAA1b.Dispose(); }
                    catch (LuaException ex) { caughtAA1b = ex; }
                    Assert(caughtAA1b != null && caughtAA1b.Message.Contains("gc failed"),
                        $"AA01b expected primary LuaException('gc failed'), got: {caughtAA1b}");
                    var aggAA1b = caughtAA1b.Data["XZLua.DisposeCleanupException"] as AggregateException;
                    Assert(aggAA1b != null && aggAA1b.InnerExceptions.Count == 2 &&
                           aggAA1b.InnerExceptions[0].InnerException?.Message == "ev failed" &&
                           aggAA1b.InnerExceptions[1] is InvalidOperationException,
                        $"AA01b expected AggregateException(ev failed, callback alive), got: {caughtAA1b.Data["XZLua.DisposeCleanupException"]}");
                    Assert(pubAA1b.RemoveCalls == 1 && pubAA1b.ListenerCount == 1,
                        $"AA01b expected RemoveCalls=1 ListenerCount=1, got {pubAA1b.RemoveCalls}/{pubAA1b.ListenerCount}");
                    Assert(RawLField(envAA1b) != IntPtr.Zero, "AA01b strict mode must keep VM open while listener held!");
                    pubAA1b.ClearAll();
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    envAA1b.Dispose();
                    Assert(RawLField(envAA1b) == IntPtr.Zero && envAA1b.Global == null && pubAA1b.RemoveCalls == 1,
                        "AA01b retry Dispose failed!");

                    // AB01a: Already-unreferenced temporary delegate + throwing Lua __gc + normal event subscription
                    // (NO manual GC before Dispose!): precheck MUST finish managed GC + refQueue convergence,
                    // detach the normal event, close rawL on FIRST Dispose(), and rethrow LuaException('gc failed')!
                    var normPub1 = new AB01NormalEventPub();
                    var envAB1a = new LuaEnv();
                    IntPtr savedAB1a = RawLField(envAB1a);
                    var weakTemp = DropTempDelegateAB01(envAB1a);
                    envAB1a.Global.Set("np", normPub1);
                    envAB1a.DoString(@"
                        np:Changed('+', function(x) end)
                        collectgarbage('stop')
                        local t = setmetatable({}, { __gc = function() error('gc failed') end })
                    ");
                    LuaException caughtAB1a = null;
                    try { envAB1a.Dispose(); }
                    catch (LuaException ex) { caughtAB1a = ex; }
                    Assert(caughtAB1a != null && caughtAB1a.Message.Contains("gc failed"),
                        $"AB01a expected LuaException('gc failed'), got: {caughtAB1a}");
                    Assert(RawLField(envAB1a) == IntPtr.Zero && envAB1a.Global == null &&
                           ObjectTranslatorPool.Instance.Find(savedAB1a) == null,
                        "AB01a FIRST Dispose() must close VM when temporary delegate has no strong refs!");
                    Assert(normPub1.RemoveCalls == 1 && normPub1.ListenerCount == 0,
                        $"AB01a normal event must be detached once, got RemoveCalls={normPub1.RemoveCalls}");
                    Assert(!weakTemp.IsAlive, "AB01a dropped temporary delegate should have been collected!");

                    // AB01b: Reverse control — genuinely held C# delegate + throwing __gc keeps VM open,
                    // keeps delegate callable, does not detach events; once released, retry Dispose closes cleanly!
                    var normPub2 = new AB01NormalEventPub();
                    var envAB1b = new LuaEnv();
                    RunAB01HeldDelegateWithGcThrow(envAB1b, normPub2);
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    envAB1b.Dispose();
                    Assert(RawLField(envAB1b) == IntPtr.Zero && envAB1b.Global == null &&
                           normPub2.RemoveCalls == 1 && normPub2.ListenerCount == 0,
                        "AB01b retry Dispose must detach normal event and close VM!");

                    // AB03 + AC03: Multiple failing custom events in a single DetachEvents() call must expose ALL causes
                    // with intact outer exception type, message, InnerException chain, and exact B->A order across BOTH
                    // reflection fallback AND direct-bound SignatureCalls.BindEvent!
                    var eventAccessorMethod = typeof(SignatureCalls).GetMethod("EventAccessor", BindingFlags.Static | BindingFlags.NonPublic);
                    Assert(eventAccessorMethod != null, "AC03 missing SignatureCalls.EventAccessor");
                    Assert(eventAccessorMethod.Invoke(null, new object[] { typeof(Z02ListEventPub).GetEvent("Changed").GetRemoveMethod() }) == null,
                        "AC03 Z02ListEventPub must use reflection path");
                    Assert(eventAccessorMethod.Invoke(null, new object[] { typeof(AC03DirectPub).GetEvent("Changed").GetRemoveMethod() }) != null,
                        "AC03 AC03DirectPub must use direct BindEvent<O,Action<int>> path");
                    foreach (bool withGcThrow in new[] { false, true })
                    {
                        // Path 1: Reflection fallback (Z02ListEventPub)
                        var pubA = new Z02ListEventPub { ThrowAfter = true, ErrorMessage = "err-A", InnerErrorMessage = "details-A" };
                        var pubB = new Z02ListEventPub { ThrowAfter = true, ErrorMessage = "err-B", InnerErrorMessage = "details-B" };
                        var envAB3 = new LuaEnv();
                        envAB3.Global.Set("pA", pubA);
                        envAB3.Global.Set("pB", pubB);
                        envAB3.DoString(@"
                            pA:Changed('+', function(x) end)
                            pB:Changed('+', function(x) end)
                        " + (withGcThrow ? "collectgarbage('stop'); local t = setmetatable({}, { __gc = function() error('gc failed') end })" : ""));
                        Exception caughtAB3 = null;
                        try { envAB3.Dispose(); }
                        catch (Exception ex) { caughtAB3 = ex; }
                        Assert(pubA.RemoveCalls == 1 && pubB.RemoveCalls == 1 &&
                               pubA.ListenerCount == 0 && pubB.ListenerCount == 0,
                            $"AB03/AC03-refl(gc={withGcThrow}) remove/listener counts wrong!");
                        Assert(RawLField(envAB3) == IntPtr.Zero && envAB3.Global == null,
                            $"AB03/AC03-refl(gc={withGcThrow}) VM must close when all listeners removed!");
                        Exception detachEx = withGcThrow
                            ? caughtAB3?.Data["XZLua.DisposeCleanupException"] as Exception
                            : caughtAB3;
                        if (withGcThrow)
                            Assert(caughtAB3 is LuaException && caughtAB3.Message.Contains("gc failed"),
                                $"AB03(gc=true) primary error mismatch: {caughtAB3}");
                        var detachAgg = detachEx?.Data["XZLua.EventDetachExceptions"] as AggregateException;
                        Assert(detachAgg != null && detachAgg.InnerExceptions.Count == 2,
                            $"AB03/AC03-refl(gc={withGcThrow}) missing EventDetachExceptions: {detachEx}");
                        Assert(detachAgg.InnerExceptions[0] is InvalidOperationException &&
                               detachAgg.InnerExceptions[0].Message == "err-B" &&
                               detachAgg.InnerExceptions[0].InnerException?.Message == "details-B" &&
                               detachAgg.InnerExceptions[1] is InvalidOperationException &&
                               detachAgg.InnerExceptions[1].Message == "err-A" &&
                               detachAgg.InnerExceptions[1].InnerException?.Message == "details-A" &&
                               ReferenceEquals(detachEx.InnerException, detachAgg.InnerExceptions[0]),
                            $"AC03-refl(gc={withGcThrow}) exception chain/order mismatch: {detachAgg}");

                        // Path 2: Direct-bound SignatureCalls.BindEvent<AC03DirectPub, Action<int>>
                        var dPubA = new AC03DirectPub { ErrorMessage = "err-A", InnerErrorMessage = "details-A" };
                        var dPubB = new AC03DirectPub { ErrorMessage = "err-B", InnerErrorMessage = "details-B" };
                        var envAC3 = new LuaEnv();
                        envAC3.Global.Set("pA", dPubA);
                        envAC3.Global.Set("pB", dPubB);
                        envAC3.DoString(@"
                            pA:Changed('+', function(x) end)
                            pB:Changed('+', function(x) end)
                        " + (withGcThrow ? "collectgarbage('stop'); local t = setmetatable({}, { __gc = function() error('gc failed') end })" : ""));
                        Exception caughtAC3 = null;
                        try { envAC3.Dispose(); }
                        catch (Exception ex) { caughtAC3 = ex; }
                        Assert(dPubA.RemoveCalls == 1 && dPubB.RemoveCalls == 1 &&
                               dPubA.ListenerCount == 0 && dPubB.ListenerCount == 0,
                            $"AC03-direct(gc={withGcThrow}) remove/listener counts wrong!");
                        Assert(RawLField(envAC3) == IntPtr.Zero && envAC3.Global == null,
                            $"AC03-direct(gc={withGcThrow}) VM must close!");
                        Exception dDetachEx = withGcThrow
                            ? caughtAC3?.Data["XZLua.DisposeCleanupException"] as Exception
                            : caughtAC3;
                        var dAgg = dDetachEx?.Data["XZLua.EventDetachExceptions"] as AggregateException;
                        Assert(dAgg != null && dAgg.InnerExceptions.Count == 2 &&
                               dAgg.InnerExceptions[0] is InvalidOperationException &&
                               dAgg.InnerExceptions[0].Message == "err-B" &&
                               dAgg.InnerExceptions[0].InnerException?.Message == "details-B" &&
                               dAgg.InnerExceptions[1] is InvalidOperationException &&
                               dAgg.InnerExceptions[1].Message == "err-A" &&
                               dAgg.InnerExceptions[1].InnerException?.Message == "details-A" &&
                               ReferenceEquals(dDetachEx.InnerException, dAgg.InnerExceptions[0]),
                            $"AC03-direct(gc={withGcThrow}) lost outer business exception or order: {dAgg}");
                    }

                    // AE01: Indeterminate event detach (opaque publisher + throwing remove) MUST retain
                    // the subscription entry so a subsequent Dispose() can retry and detach cleanly!
                    {
                        var pubAE1 = new AE01OpaqueEventPub { FailRemove = true };
                        var envAE1 = new LuaEnv();
                        envAE1.Global.Set("pubAE1", pubAE1);
                        envAE1.DoString("ae1_hits = 0; pubAE1:Tick('+', function(v) ae1_hits = ae1_hits + v end)");
                        pubAE1.Fire(3);
                        Assert(Convert.ToInt32(envAE1.Global.Get<int>("ae1_hits")) == 3, "AE01 initial event fire failed");
                        Exception firstAE1 = null;
                        try { envAE1.Dispose(); }
                        catch (Exception ex) { firstAE1 = ex; }
                        Assert(firstAE1 is InvalidOperationException && pubAE1.RemoveCalls == 1 && pubAE1.ListenerCount == 1,
                            $"AE01 first Dispose expected Indeterminate error + retained listener, got ex={firstAE1}, rm={pubAE1.RemoveCalls}, cnt={pubAE1.ListenerCount}");
                        // Retry after publisher recovers: retained entry MUST detach and close cleanly!
                        pubAE1.FailRemove = false;
                        envAE1.Dispose();
                        Assert(pubAE1.RemoveCalls == 2 && pubAE1.ListenerCount == 0,
                            $"AE01 retry Dispose did not re-detach retained Indeterminate entry: rm={pubAE1.RemoveCalls}, cnt={pubAE1.ListenerCount}");
                        Assert(RawLField(envAE1) == IntPtr.Zero && envAE1.Global == null,
                            "AE01 VM must close after retry Dispose succeeds!");
                    }

                    // AC01: 2 consecutive throwing Lua __gc finalizers followed by 3rd finalizer releasing a C# delegate:
                    // FIRST default Dispose() MUST run all finalizers, collect the released delegate, close rawL cleanly,
                    // preserve primary 'fail-2' + secondary 'fail-1', and NOT falsely report an active callback!
                    {
                        var holder = new AC01DelegateHolder();
                        var envAC1 = new LuaEnv();
                        IntPtr savedAC1 = RawLField(envAC1);
                        holder.Hold(envAC1);
                        envAC1.Global.Set("p", holder);
                        envAC1.DoString(@"
                            collectgarbage('stop')
                            local last = setmetatable({}, { __gc = function() p:Release() end })
                            for i = 1, 2 do
                                local id = i
                                local item = setmetatable({}, {
                                    __gc = function() error('fail-' .. id) end
                                })
                            end
                        ");
                        LuaException caughtAC1 = null;
                        try { envAC1.Dispose(); }
                        catch (LuaException ex) { caughtAC1 = ex; }
                        Assert(holder.Called == 1 && holder.Current == null,
                            $"AC01 expected holder.Called=1 Current=null, got {holder.Called}/{holder.Current}");
                        Assert(caughtAC1 != null && caughtAC1.Message.Contains("fail-2"),
                            $"AC01 expected primary 'fail-2', got: {caughtAC1}");
                        var secAC1 = caughtAC1.Data["XZLua.DisposeCleanupException"] as Exception;
                        Assert(secAC1 is LuaException && secAC1.Message.Contains("fail-1"),
                            $"AC01 expected single secondary LuaException('fail-1') with NO false callback leak, got: {secAC1}");
                        Assert(RawLField(envAC1) == IntPtr.Zero && envAC1.Global == null &&
                               ObjectTranslatorPool.Instance.Find(savedAC1) == null,
                            "AC01 FIRST Dispose() left VM open after 2 throwing finalizers + released delegate!");

                        // AC01 reverse control: genuinely held external delegate + 2 throwing finalizers must keep
                        // VM open & executable (preserving both fail-2/fail-1 + callback leak), then close on retry!
                        var heldHolder = new AC01DelegateHolder();
                        var envAC1b = new LuaEnv();
                        heldHolder.Hold(envAC1b);
                        envAC1b.DoString(@"
                            collectgarbage('stop')
                            for i = 1, 2 do
                                local id = i
                                local item = setmetatable({}, {
                                    __gc = function() error('held-fail-' .. id) end
                                })
                            end
                        ");
                        LuaException caughtAC1b = null;
                        try { envAC1b.Dispose(); }
                        catch (LuaException ex) { caughtAC1b = ex; }
                        Assert(caughtAC1b != null && caughtAC1b.Message.Contains("held-fail-2"),
                            $"AC01-held expected primary 'held-fail-2', got: {caughtAC1b}");
                        Assert(RawLField(envAC1b) != IntPtr.Zero, "AC01-held must keep VM open while external ref held!");
                        Assert(Convert.ToInt32(envAC1b.DoString("return 6 * 7")[0]) == 42, "AC01-held VM must remain executable!");
                        heldHolder.Release();
                        GC.Collect();
                        GC.WaitForPendingFinalizers();
                        envAC1b.Dispose();
                        Assert(RawLField(envAC1b) == IntPtr.Zero && envAC1b.Global == null,
                            "AC01-held retry Dispose failed after releasing external ref!");
                    }
                }

                // Z05: MaxCheckPerTick bounds destroyed UnityEngine.Object checks in objects.Check,
                // while refQueue is ALWAYS drained completely on every Tick().
                using (var envZ05 = new LuaEnv { MaxCheckPerTick = 1 })
                {
                    var tr = TranslatorOf(envZ05);
                    var revField = typeof(ObjectTranslator).GetField("reverseMap", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
                    var refQueueField = typeof(LuaEnv).GetField("refQueue", BindingFlags.Instance | BindingFlags.NonPublic);
                    Assert(revField != null && refQueueField != null, "Z05 reflection setup failed");
                    var revMap = (System.Collections.IDictionary)revField.GetValue(tr);
                    var refQueueObj = refQueueField.GetValue(envZ05);
                    var countProp = refQueueObj.GetType().GetProperty("Count", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);

                    var uos = new UnityEngine.Object[6];
                    for (int i = 0; i < uos.Length; ++i)
                    {
                        uos[i] = new UnityEngine.Object { name = "z05_" + i };
                        envZ05.Global.Set("z05_u" + i, uos[i]);
                    }
                    foreach (var u in uos) Assert(revMap.Contains(u), "Z05 UnityEngine.Object missing from reverseMap");
                    foreach (var u in uos) UnityEngine.Object.Destroy(u);

                    EnqueueFinalizableLuaTables(envZ05, 4);
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    if (countProp != null)
                        Assert((int)countProp.GetValue(refQueueObj) >= 4, "Z05 expected >= 4 queued refs before Tick()");

                    envZ05.Tick(); // MaxCheckPerTick = 1
                    if (countProp != null)
                        Assert((int)countProp.GetValue(refQueueObj) == 0, "Z05 Tick() did NOT drain refQueue completely!");
                    int stillPresent = 0;
                    foreach (var u in uos) if (revMap.Contains(u)) stillPresent++;
                    Assert(stillPresent >= uos.Length - 1,
                        $"Z05 MaxCheckPerTick=1 evicted too many UnityEngine.Objects in 1 tick: {uos.Length - stillPresent}");

                    for (int t = 0; t < 128 && stillPresent > 0; ++t)
                    {
                        envZ05.Tick();
                        stillPresent = 0;
                        foreach (var u in uos) if (revMap.Contains(u)) stillPresent++;
                    }
                    Assert(stillPresent == 0, $"Z05 destroyed UnityEngine.Objects never evicted (remaining={stillPresent})!");
                }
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

        # 9. 0.2.27 Single-Source-of-Truth architectural invariants (WorldX #1-#7, X03/X04/X08/X09)
        assert 'if (is_valuetype && TryCustomPush(L, type, o))' in ot, 'WorldX #1 ObjectTranslator.Push(L, object) missing TryCustomPush!'
        assert 'Buffer.BlockCopy' not in le, 'WorldX #4 LuaEnv.LoadBuffer still copies byte[] in C#!'
        assert 'public void OverridePushAndGetAndUpdate<T>(' in ot, 'WorldX #5 ObjectTranslator missing OverridePushAndGetAndUpdate<T>!'
        assert 'public void ClearDelegateBridges()' in ot, 'WorldX #7 ObjectTranslator missing ClearDelegateBridges()!'
        assert 'public void Dispose(bool dispose, bool clearDelegateBridges)' in le, 'WorldX #7 LuaEnv missing opt-in Dispose(bool, bool)!'
        assert 'public bool ThrowOnUntrackedDelegatesOnDispose { get; set; } = true;' in le, '0.2.28 P0 #4 LuaEnv missing ThrowOnUntrackedDelegatesOnDispose!'
        assert 'public int MaxCheckPerTick' in le, '0.2.28 LuaEnv missing MaxCheckPerTick property!'
        detach_pos = le.find('DetachEvents(false);\n                    translator.ClearDelegateBridges();')
        assert detach_pos > 0, '0.2.28 P0 #4 Dispose(bool, bool) must run DetachEvents() BEFORE ClearDelegateBridges()!'
        assert '_G = null;' in le, '0.2.28 P0 #4 Dispose must clear _G = null!'
        assert 'ObjectTranslator_HasAnyCustomCaster' in ce, 'X03 CodeEmit missing HasAnyCustomCaster check!'
        assert 'method.IsSpecialName && accessorMethods.Contains(method)' in ce, 'X08 CodeEmit.EmitInterfaceImpl still uses prefix-only skip!'
        assert 'indexer:GetGetMethod(false)' in ib_tpl and 'indexer:GetSetMethod(false)' in ib_tpl, 'X04 LuaInterfaceBridge.tpl.txt missing explicit GetGetMethod(false)/GetSetMethod(false)!'
        assert 'UnK(parameter.Name)' in ib_tpl, 'X09 LuaInterfaceBridge.tpl.txt missing UnK(parameter.Name)!'

        # WorldX #6: All XZNativeLib.Name P/Imports centralized in native/XZNativeApi.cs
        api_cs = (ROOT / 'native/XZNativeApi.cs').read_text('utf8')
        assert 'XZLUA_DYNAMIC_NATIVE' in api_cs and 'BindDynamic(' in api_cs and 'UnbindDynamic(' in api_cs, \
            'WorldX #6 XZNativeApi.cs missing XZLUA_DYNAMIC_NATIVE loader API!'
        for cs_name in ('ScalarHost.cs', 'VMCalls.cs', 'Layout.cs'):
            body = (ROOT / 'native' / cs_name).read_text('utf8')
            assert '[DllImport(XZNativeLib.Name' not in body, \
                f'WorldX #6 native/{cs_name} still declares raw [DllImport(XZNativeLib.Name)] outside XZNativeApi.cs!'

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
    return ed, dotnet, rt_files, [*net6_refs, shim_dll], shim_dll, live_pkg / 'Editor/Template'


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


def _verify_production_slab(dll_path: Path):
    """Verify #13 aligned Slab allocator is genuinely active on non-ASan production DLLs and returns empty slabs."""
    import ctypes
    lib = ctypes.CDLL(str(dll_path))
    lib.luaL_newstate.restype = ctypes.c_void_p
    lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
    lib.lua_close.argtypes = [ctypes.c_void_p]
    lib.luaL_loadstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.luaL_loadstring.restype = ctypes.c_int
    lib.lua_pcallk.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ssize_t, ctypes.c_void_p]
    lib.lua_pcallk.restype = ctypes.c_int
    lib.xzlua_alloc_stats.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.xzlua_alloc_stats.restype = ctypes.c_int

    L = lib.luaL_newstate()
    assert L, f'{dll_path}: luaL_newstate failed'
    try:
        lib.luaL_openlibs(L)
        slabs0, bytes0, used0 = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_size_t()
        active = lib.xzlua_alloc_stats(L, ctypes.byref(slabs0), ctypes.byref(bytes0), ctypes.byref(used0))
        assert active == 1, f'{dll_path}: expected active non-ASan Slab allocator (got {active})'
        assert slabs0.value >= 1 and bytes0.value == slabs0.value * 16384

        script_grow = (
            b"local t = {}\n"
            b"for i = 1, 8000 do t[i] = { a = i, b = i * 2, s = 'slab_' .. i } end\n"
            b"_G.__slab_t = t\n"
        )
        assert lib.luaL_loadstring(L, script_grow) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        slabs1, bytes1, used1 = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_size_t()
        assert lib.xzlua_alloc_stats(L, ctypes.byref(slabs1), ctypes.byref(bytes1), ctypes.byref(used1)) == 1
        assert slabs1.value > slabs0.value + 10, f'{dll_path}: Slab did not grow ({slabs0.value} -> {slabs1.value})'

        script_free = b"_G.__slab_t = nil; collectgarbage('collect'); collectgarbage('collect')\n"
        assert lib.luaL_loadstring(L, script_free) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        slabs2, bytes2, used2 = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_size_t()
        assert lib.xzlua_alloc_stats(L, ctypes.byref(slabs2), ctypes.byref(bytes2), ctypes.byref(used2)) == 1
        assert slabs2.value < slabs1.value // 2, (
            f'{dll_path}: Slab did not free surplus empty slabs ({slabs1.value} -> {slabs2.value})'
        )
        # Z06: Verify usedBlocks returns to baseline and retaining up to 1 hot spare slab
        # per size class allows same-class reallocation without growing slab count!
        script_z06_alloc = (
            b"local z = {}\n"
            b"for i = 1, 120 do z[i] = { a = i, b = i + 1, c = i + 2, d = i + 3 } end\n"
            b"_G.__z06_tmp = z\n"
        )
        script_z06_free = b"_G.__z06_tmp = nil; collectgarbage('collect'); collectgarbage('collect')\n"
        # Prime baseline after big burst so spare pages are settled
        assert lib.luaL_loadstring(L, script_z06_free) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        s_base, _, u_base = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_size_t()
        assert lib.xzlua_alloc_stats(L, ctypes.byref(s_base), ctypes.byref(bytes2), ctypes.byref(u_base)) == 1
        assert lib.luaL_loadstring(L, script_z06_alloc) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        s_mid, _, u_mid = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_size_t()
        assert lib.xzlua_alloc_stats(L, ctypes.byref(s_mid), ctypes.byref(bytes2), ctypes.byref(u_mid)) == 1
        assert u_mid.value > u_base.value + 100, f'{dll_path}: Z06 usedBlocks did not grow ({u_base.value} -> {u_mid.value})'
        assert lib.luaL_loadstring(L, script_z06_free) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        s_after, _, u_after = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_size_t()
        assert lib.xzlua_alloc_stats(L, ctypes.byref(s_after), ctypes.byref(bytes2), ctypes.byref(u_after)) == 1
        assert u_after.value <= u_base.value + 4, (
            f'{dll_path}: Z06 usedBlocks did not return to baseline ({u_base.value} -> {u_after.value})'
        )
        # Re-allocating a small batch (fits inside retained spare pages) must NOT grow slab count!
        script_z06_reuse = (
            b"local r = {}\n"
            b"for i = 1, 16 do r[i] = { a = i, b = i + 1, c = i + 2, d = i + 3 } end\n"
            b"_G.__z06_tmp = r\n"
        )
        assert lib.luaL_loadstring(L, script_z06_reuse) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        s_reuse, _, u_reuse = ctypes.c_size_t(), ctypes.c_size_t(), ctypes.c_size_t()
        assert lib.xzlua_alloc_stats(L, ctypes.byref(s_reuse), ctypes.byref(bytes2), ctypes.byref(u_reuse)) == 1
        assert s_reuse.value <= s_after.value, (
            f'{dll_path}: Z06 spare slab was not reused ({s_after.value} -> {s_reuse.value})'
        )
        assert u_reuse.value > u_after.value
        assert lib.luaL_loadstring(L, script_z06_free) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        # #29: Verify xlua.memory_stats() on production non-ASan DLL reports active slab metrics
        lib.luaopen_xlua.argtypes = [ctypes.c_void_p]
        lib.luaopen_xlua.restype = ctypes.c_int
        lib.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.luaopen_xlua(L)
        lib.lua_settop(L, 0)
        script_mstats = (
            b"local st = xlua.memory_stats()\n"
            b"assert(st.slab_active == true, 'slab_active must be true on production DLL')\n"
            b"assert(st.slab_count >= 1 and st.slab_bytes == st.slab_count * 16384)\n"
            b"assert(st.total_bytes > 0 and st.proto_count >= 1 and st.proto_bytes > 0)\n"
        )
        assert lib.luaL_loadstring(L, script_mstats) == 0 and lib.lua_pcallk(L, 0, 0, 0, 0, None) == 0
        res = {
            'slabsInit': slabs0.value,
            'slabsPeak': slabs1.value,
            'slabsAfterGc': slabs2.value,
            'z06BaseUsed': u_base.value,
            'z06AfterUsed': u_after.value,
            'z06ReuseSlabs': s_reuse.value,
        }
    finally:
        lib.lua_close(L)

    # #30a: Verify xzlua_set_page_allocator (Unity SwapHeap hook contract: 16 KiB alignment,
    # large >=16 KiB blocks, per-VM snapshotting, and exact 0-leak alloc/free pairing!)
    page_alloc_t = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t)
    page_free_t = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_size_t)
    lib.xzlua_set_page_allocator.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.xzlua_set_page_allocator.restype = ctypes.c_int
    ucrt = ctypes.CDLL('ucrtbase')
    ucrt._aligned_malloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
    ucrt._aligned_malloc.restype = ctypes.c_void_p
    ucrt._aligned_free.argtypes = [ctypes.c_void_p]
    ucrt._aligned_free.restype = None

    live_pages: dict[int, int] = {}
    hook_stats = {'slab_allocs': 0, 'large_allocs': 0, 'frees': 0, 'bad_align': 0, 'bad_free': 0}

    @page_alloc_t
    def _mock_page_alloc(align: int, size: int):
        if align != 16384 or size < 16384:
            hook_stats['bad_align'] += 1
        ptr = ucrt._aligned_malloc(size, align)
        if ptr:
            if (ptr & 16383) != 0:
                hook_stats['bad_align'] += 1
            live_pages[ptr] = size
            if size == 16384:
                hook_stats['slab_allocs'] += 1
            else:
                hook_stats['large_allocs'] += 1
        return ptr

    @page_free_t
    def _mock_page_free(ptr: int, size: int):
        if not ptr:
            return
        expected = live_pages.pop(ptr, None)
        if expected != size:
            hook_stats['bad_free'] += 1
        hook_stats['frees'] += 1
        ucrt._aligned_free(ptr)

    alloc_ptr = ctypes.cast(_mock_page_alloc, ctypes.c_void_p).value
    free_ptr = ctypes.cast(_mock_page_free, ctypes.c_void_p).value
    # Partial hook registration must fail cleanly (return 0)
    assert lib.xzlua_set_page_allocator(alloc_ptr, None) == 0
    assert lib.xzlua_set_page_allocator(None, free_ptr) == 0
    assert lib.xzlua_set_page_allocator(alloc_ptr, free_ptr) == 1
    L2 = lib.luaL_newstate()
    assert L2, f'{dll_path}: luaL_newstate with custom page hook failed'
    # Immediately restore default hooks BEFORE running/closing L2 to prove per-VM snapshotting!
    assert lib.xzlua_set_page_allocator(None, None) == 1
    try:
        lib.luaL_openlibs(L2)
        script_pages = (
            b"local t = {}\n"
            b"for i = 1, 2000 do t[i] = { x = i, y = i * 2 } end\n"
            b"local big = string.rep('A', 40000)\n"
            b"assert(#big == 40000 and t[2000].y == 4000)\n"
        )
        assert lib.luaL_loadstring(L2, script_pages) == 0 and lib.lua_pcallk(L2, 0, 0, 0, 0, None) == 0
    finally:
        lib.lua_close(L2)
    assert hook_stats['slab_allocs'] >= 2, f'{dll_path}: page hook missed slabs: {hook_stats}'
    assert hook_stats['large_allocs'] >= 1, f'{dll_path}: page hook missed >=16 KiB large block: {hook_stats}'
    assert hook_stats['bad_align'] == 0, f'{dll_path}: page hook alignment violation: {hook_stats}'
    assert hook_stats['bad_free'] == 0, f'{dll_path}: page hook mismatched ptr/size free: {hook_stats}'
    assert len(live_pages) == 0, f'{dll_path}: page hook leaked {len(live_pages)} pages after lua_close!'

    # AD02: Tight host page quota — shrinking a 32 KiB large page to 16 KiB (and across the 16 KiB
    # threshold down to 8 KiB) MUST NOT require extra host pages, MUST return non-NULL, MUST preserve
    # payload bytes, and MUST return the exact original 32 KiB capacity to pageFree on free!
    lua_alloc_t = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t)
    lib.lua_getallocf.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    lib.lua_getallocf.restype = ctypes.c_void_p

    q_live: dict[int, int] = {}
    q_state = {'used': 0, 'limit': 1 << 30, 'alloc_calls_after_cap': 0, 'bad_free': 0}

    @page_alloc_t
    def _quota_page_alloc(align: int, size: int):
        if q_state['used'] + size > q_state['limit']:
            q_state['alloc_calls_after_cap'] += 1
            return None
        ptr = ucrt._aligned_malloc(size, align)
        if ptr:
            q_live[ptr] = size
            q_state['used'] += size
        return ptr

    @page_free_t
    def _quota_page_free(ptr: int, size: int):
        if not ptr:
            return
        expected = q_live.pop(ptr, None)
        if expected != size:
            q_state['bad_free'] += 1
        else:
            q_state['used'] -= size
        ucrt._aligned_free(ptr)

    assert lib.xzlua_set_page_allocator(
        ctypes.cast(_quota_page_alloc, ctypes.c_void_p).value,
        ctypes.cast(_quota_page_free, ctypes.c_void_p).value,
    ) == 1
    L3 = lib.luaL_newstate()
    assert L3, f'{dll_path}: AD02 luaL_newstate failed'
    assert lib.xzlua_set_page_allocator(None, None) == 1
    try:
        ud = ctypes.c_void_p()
        af_addr = lib.lua_getallocf(L3, ctypes.byref(ud))
        assert af_addr, f'{dll_path}: AD02 lua_getallocf returned NULL'
        allocf = lua_alloc_t(af_addr)
        # Leave EXACTLY 32 KiB remaining host page quota!
        q_state['limit'] = q_state['used'] + 32768
        p32 = allocf(ud, None, 0, 32768)
        assert p32, f'{dll_path}: AD02 initial 32 KiB page alloc failed'
        ctypes.memset(p32, 0xA5, 32768)
        # Shrink 32 KiB -> 16 KiB with 0 spare page quota: MUST succeed in-place (non-NULL) & preserve bytes!
        p16 = allocf(ud, p32, 32768, 16384)
        assert p16, f'{dll_path}: AD02 32 KiB -> 16 KiB shrink returned NULL under tight quota!'
        assert ctypes.string_at(p16, 16384) == b'\xa5' * 16384, f'{dll_path}: AD02 16 KiB shrink corrupted data!'
        # Shrink across 16 KiB threshold (16 KiB -> 8 KiB) with 0 spare page quota: MUST succeed & preserve bytes!
        p8 = allocf(ud, p16, 16384, 8192)
        assert p8, f'{dll_path}: AD02 16 KiB -> 8 KiB shrink returned NULL!'
        assert ctypes.string_at(p8, 8192) == b'\xa5' * 8192, f'{dll_path}: AD02 8 KiB shrink corrupted data!'
        # Free the shrunk block and verify exact original 32 KiB capacity was released to host!
        allocf(ud, p8, 8192, 0)
        # Also test shrink -> grow back up to 32 KiB (within original tracked capacity) with 0 spare quota!
        p32b = allocf(ud, None, 0, 32768)
        assert p32b, f'{dll_path}: AD02 2nd 32 KiB alloc failed (first 32 KiB was not freed!)'
        ctypes.memset(p32b, 0x5A, 16384)
        p16b = allocf(ud, p32b, 32768, 16384)
        assert p16b
        p32c = allocf(ud, p16b, 16384, 32768)
        assert p32c and ctypes.string_at(p32c, 16384) == b'\x5a' * 16384
        allocf(ud, p32c, 32768, 0)
    finally:
        lib.lua_close(L3)
    assert q_state['bad_free'] == 0, f'{dll_path}: AD02 pageFree received wrong size: {q_state}'
    assert len(q_live) == 0 and q_state['used'] == 0, f'{dll_path}: AD02 leaked host pages: {q_live}'

    res['pageHook'] = hook_stats
    return res


def run_managed_differential_gate():
    lint_architecture()
    if os.name != 'nt':
        return {'skipped': True, 'lintOk': True, 'ok': True}
    with scratch() as td:
        work = Path(td)
        env_info = _setup_env(work)
        if env_info is None:
            return {'skipped': True, 'lintOk': True, 'ok': True}
        ed, dotnet, rt_files, base_refs, shim_dll, tpl_dir = env_info
        dlls = funplus_upm.resolve_win64_dlls()
        slab_stats = {tag: _verify_production_slab(dlls[tag]) for tag in ('bridge', 'aot', 'jit')}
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

        # 2. UNITY_EDITOR non-Gen CodeEmit (Oracle 3 V04 + W10 + X03 + X08 + live X04/X09 TemplateEngine)
        ed_dir, ed_drv, _, _ = _build_variant(ed, work, 'editor', rt_files, base_refs, shim_dll, [*base_defs, 'UNITY_EDITOR'])
        out_ed = _run_variant(dotnet, ed_dir, ed_drv, dlls['aot'], 'editor_v04', fast=True, late_dll=tpl_dir)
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

        return {'skipped': False, 'lintOk': True, 'ok': True, 'slabStats': slab_stats, 'runs': len(results), 'results': results}


if __name__ == '__main__':
    rep = run_managed_differential_gate()
    print(json.dumps(rep, indent=2))
