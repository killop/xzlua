"""Live .NET 6 managed-to-native torture suite against all 3 real Win64 xlua.dll engines (D+/E1/E2).

Compiles the ACTUAL dist/0.2.19 XZLua.Runtime.dll against a pure-managed UnityEngineShim
and executes real new LuaEnv() workloads across D+ (bridge), E1 (aot), and E2 (jit):
  - OverloadMethodWrap.Cost (float vs short/decimal, negative vs unsigned, Nullable<T>)
  - MethodDescription.Default (Nullable<T>, Enum, interface, object, string defaults)
  - 8-thread concurrent DelegateBridge + forced Lua exceptions (THREAD_SAFE Monitor lock safety)
  - CS[obj:GetType()] on unseen types under strict _G guard
  - Ray/Bounds/Vector3/Vector2 table codecs, v[0.0]=x, structclone, genaccessor guidance
  - Event subscribe/fire/unsubscribe + LuaEnv.Dispose AllDelegateBridgeReleased ordering
  - 16-cycle sequential + 4-way simultaneous LuaEnv churn & isolation
  - EnableNativeFastPath kill-switch toggle + 3-engine deterministic checksum parity
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

import csc_matrix
from freeze import ROOT, check
import funplus_upm
from workdirs import TEST_ROOT

RUNTIMECONFIG_NET6 = json.dumps({
    'runtimeOptions': {
        'tfm': 'net6.0',
        'framework': {
            'name': 'Microsoft.NETCore.App',
            'version': '6.0.21',
        },
    }
}, indent=2) + '\n'

# Pure-managed UnityEngine shim with exact Unity 2022.3 struct layouts & zero native Unity icalls.
UNITY_SHIM_CS = r'''
using System;
using System.Runtime.InteropServices;

namespace System
{
    // Unity Mono/IL2CPP exposes System.MonoType in mscorlib; provide a shim so
    // stock xLua LuaEnv..ctor()'s Alias(typeof(Type), "System.MonoType") succeeds under .NET 6.
    public sealed class MonoType {}
}

namespace UnityEngine
{
    public enum RuntimePlatform { WindowsPlayer = 2, WindowsEditor = 7 }
    public enum RuntimeInitializeLoadType { AfterSceneLoad = 0, BeforeSceneLoad = 1, SubsystemRegistration = 4 }

    [AttributeUsage(AttributeTargets.Method, AllowMultiple = true)]
    public class RuntimeInitializeOnLoadMethodAttribute : Attribute
    {
        public RuntimeInitializeOnLoadMethodAttribute() {}
        public RuntimeInitializeOnLoadMethodAttribute(RuntimeInitializeLoadType loadType) {}
    }

    public interface ISerializationCallbackReceiver
    {
        void OnBeforeSerialize();
        void OnAfterDeserialize();
    }

    public class Object
    {
        public string name { get; set; }
        internal bool _destroyed;
        public static void Destroy(Object obj) { if (!ReferenceEquals(obj, null)) obj._destroyed = true; }
        public static bool operator ==(Object a, Object b)
        {
            bool an = ReferenceEquals(a, null) || a._destroyed;
            bool bn = ReferenceEquals(b, null) || b._destroyed;
            if (an && bn) return true;
            if (an || bn) return false;
            return ReferenceEquals(a, b);
        }
        public static bool operator !=(Object a, Object b) => !(a == b);
        public override bool Equals(object o) => ReferenceEquals(this, o);
        public override int GetHashCode() => System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(this);
        public static implicit operator bool(Object exists) => !ReferenceEquals(exists, null) && !exists._destroyed;
    }

    public class ScriptableObject : Object {}
    public class TextAsset : Object
    {
        public byte[] bytes { get; set; }
        public string text { get; set; }
    }
    public class Component : Object {}
    public class Transform : Component
    {
        public Vector3 position { get; set; }
        public Vector3 localPosition { get; set; }
    }

    public static class Application
    {
        public static RuntimePlatform platform => RuntimePlatform.WindowsPlayer;
        public static bool isPlaying => true;
        public static string streamingAssetsPath => "";
    }

    public static class Resources
    {
        public static Func<string, Object> OnLoad;
        public static Object Load(string path) => OnLoad != null ? OnLoad(path) : null;
        public static T Load<T>(string path) where T : Object => (OnLoad != null ? OnLoad(path) : null) as T;
    }

    public static class Debug
    {
        public static int WarningCount;
        public static int ErrorCount;
        public static void Log(object msg) {}
        public static void LogWarning(object msg) { System.Threading.Interlocked.Increment(ref WarningCount); }
        public static void LogError(object msg) { System.Threading.Interlocked.Increment(ref ErrorCount); }
        public static void LogException(Exception e) { System.Threading.Interlocked.Increment(ref ErrorCount); }
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Vector2
    {
        public float x, y;
        public Vector2(float x, float y) { this.x = x; this.y = y; }
        public void Set(float newX, float newY) { x = newX; y = newY; }
        public float this[int index]
        {
            get => index == 0 ? x : (index == 1 ? y : throw new IndexOutOfRangeException());
            set { if (index == 0) x = value; else if (index == 1) y = value; else throw new IndexOutOfRangeException(); }
        }
        public static Vector2 operator +(Vector2 a, Vector2 b) => new Vector2(a.x + b.x, a.y + b.y);
        public static Vector2 operator -(Vector2 a, Vector2 b) => new Vector2(a.x - b.x, a.y - b.y);
        public static Vector2 operator -(Vector2 a) => new Vector2(-a.x, -a.y);
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Vector3
    {
        public float x, y, z;
        public Vector3(float x, float y, float z) { this.x = x; this.y = y; this.z = z; }
        public void Set(float newX, float newY, float newZ) { x = newX; y = newY; z = newZ; }
        public void Scale(Vector3 scale) { x *= scale.x; y *= scale.y; z *= scale.z; }
        public void Normalize()
        {
            float m = (float)Math.Sqrt(x * x + y * y + z * z);
            if (m > 1e-5f) { x /= m; y /= m; z /= m; } else { x = y = z = 0f; }
        }
        public Vector3 normalized { get { var c = this; c.Normalize(); return c; } }
        public float this[int index]
        {
            get => index == 0 ? x : (index == 1 ? y : (index == 2 ? z : throw new IndexOutOfRangeException()));
            set { if (index == 0) x = value; else if (index == 1) y = value; else if (index == 2) z = value; else throw new IndexOutOfRangeException(); }
        }
        public static Vector3 operator +(Vector3 a, Vector3 b) => new Vector3(a.x + b.x, a.y + b.y, a.z + b.z);
        public static Vector3 operator -(Vector3 a, Vector3 b) => new Vector3(a.x - b.x, a.y - b.y, a.z - b.z);
        public static Vector3 operator -(Vector3 a) => new Vector3(-a.x, -a.y, -a.z);
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Vector4
    {
        public float x, y, z, w;
        public Vector4(float x, float y, float z, float w) { this.x = x; this.y = y; this.z = z; this.w = w; }
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Quaternion
    {
        public float x, y, z, w;
        public Quaternion(float x, float y, float z, float w) { this.x = x; this.y = y; this.z = z; this.w = w; }
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Color
    {
        public float r, g, b, a;
        public Color(float r, float g, float b, float a) { this.r = r; this.g = g; this.b = b; this.a = a; }
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Ray
    {
        public Vector3 origin { get; set; }
        public Vector3 direction { get; set; }
        public Ray(Vector3 origin, Vector3 direction) { this.origin = origin; this.direction = direction; }
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Ray2D
    {
        public Vector2 origin { get; set; }
        public Vector2 direction { get; set; }
        public Ray2D(Vector2 origin, Vector2 direction) { this.origin = origin; this.direction = direction; }
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Bounds
    {
        public Vector3 center { get; set; }
        public Vector3 size { get; set; }
        public Bounds(Vector3 center, Vector3 size) { this.center = center; this.size = size; }
    }

    namespace Scripting
    {
        [AttributeUsage(AttributeTargets.All, Inherited = false)]
        public class PreserveAttribute : Attribute {}
    }
}
'''

TORTURE_APP_CS = r'''
using LuaAPI = XLua.LuaDLL.Lua;
using RealStatePtr = System.IntPtr;

using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using UnityEngine;
using XLua;

namespace Torture
{
    public enum SampleEnum { None = 0, Alpha = 1, Beta = 2 }
    public enum EmptyEnum {}

    public struct CustomTableBox
    {
        public int A;
        public int B;
    }

    public interface ISampleBridge
    {
        int Pair(int a, int b);
        int Value { get; set; }
        int this[int index] { get; set; }
    }

    public class UnseenByLua
    {
        public int Secret = 42;
        public static int Ping() => 909;
    }

    public class OverloadAndDefaultProbe
    {
        public int Pick(short v) => 1;
        public int Pick(float v) => 2;
        public int Pick(decimal v) => 3;

        public int PickSign(uint v) => 10;
        public int PickSign(ulong v) => 20;
        public int PickSign(int v) => 30;

        public int PickNullable(int? v) => v.HasValue ? v.Value : -1;
        public int PickNullable(string s) => s != null ? s.Length + 1000 : -2;

        // 0.2.19 P2-2: Cost(nil, int?) MUST NOT penalize int? over double?!
        public int NullPick(int? a, int b) => 101 + b;
        public int NullPick(double? a, double b) => 202 + (int)b;

        // 0.2.19 P2-3: Optional `in` (ByRef) parameter with default literal
        public int OptInParam(in int x = 55) => x * 2;

        // 0.2.19 P1-5, P1-3, P2-9
        public int SumCustomBox(CustomTableBox b) => b.A * 100 + b.B;
        public int CheckEmptyEnum(EmptyEnum e) => (int)e;
        public int CheckVec2(Vector2 v) => (int)(v.x * 10 + v.y);

        public string Defaults(
            int? a = null,
            int? b = 7,
            SampleEnum e = SampleEnum.Beta,
            object o = null,
            ISampleBridge iface = null,
            string s = "hi")
        {
            return $"{(a.HasValue ? a.Value.ToString() : "null")}|{(b.HasValue ? b.Value.ToString() : "null")}|{(int)e}|{(o == null ? "null" : o.ToString())}|{(iface == null ? "null" : "set")}|{s}";
        }

        public float CheckRay(Ray r) => r.origin.x + r.origin.y + r.origin.z + r.direction.x + r.direction.y + r.direction.z;
        public float CheckBounds(Bounds b) => b.center.x + b.center.y + b.center.z + b.size.x + b.size.y + b.size.z;
        public void MutateRefVec(ref Vector3 v) { v.x += 10f; v.y += 20f; v.z += 30f; }
        public int Boom(int code) => throw new InvalidOperationException("BoomCode=" + code);

        public event Action<int> OnHit;
        public void FireHit(int v) => OnHit?.Invoke(v);
        public bool HasHitListeners => OnHit != null;

        // #05: Numeric overload bounds (forward & reversed order + single-candidate byte compat)
        public static string ByteOrFloatA(float n) => "float:" + n;
        public static string ByteOrFloatA(byte n) => "byte:" + n;
        public static string ByteOrFloatB(byte n) => "byte:" + n;
        public static string ByteOrFloatB(float n) => "float:" + n;
        public static string SByteOrFloat(sbyte n) => "sbyte:" + n;
        public static string SByteOrFloat(float n) => "float:" + n;
        public static string ShortOrFloat(short n) => "short:" + n;
        public static string ShortOrFloat(float n) => "float:" + n;
        public static string UShortOrFloat(ushort n) => "ushort:" + n;
        public static string UShortOrFloat(float n) => "float:" + n;
        public static string UIntOrDouble(uint n) => "uint:" + n;
        public static string UIntOrDouble(double n) => "double:" + n;
        public static string IntOrLong(int n) => "int:" + n;
        public static string IntOrLong(long n) => "long:" + n;
        public static byte OnlyByte(byte n) => n;
    }

    // #08: Custom event whose remove accessor reentrantly subscribes a callback in Lua
    public sealed class ReentrantEventPublisher
    {
        private Action<int> _listeners;
        public Action OnRemoveHook;
        public int ListenerCount => _listeners == null ? 0 : _listeners.GetInvocationList().Length;
        public event Action<int> E
        {
            add { _listeners += value; }
            remove
            {
                _listeners -= value;
                var hook = OnRemoveHook;
                if (hook != null)
                {
                    OnRemoveHook = null;
                    hook();
                }
            }
        }
    }

    // #09: Class with private indexer & mixed-visibility indexer (loaded BEFORE xlua.private_accessible)
    public sealed class PrivateIndexerTarget
    {
        private int _val = 4;
        private int _mixed = 10;
        private int getSecret() => _val;
        private int this[int key]
        {
            get => _val + key;
            set { _val = value; }
        }
        public int this[long key]
        {
            get => _mixed + (int)key;
            private set { _mixed = value; }
        }
    }
}

namespace XLua
{
    internal sealed class XZLuaPacked
    {
        public static void UnPack(ObjectTranslator translator, RealStatePtr L, int idx, out Vector3 val)
        {
            val = new Vector3();
            int top = LuaAPI.lua_gettop(L);
            if (Utils.LoadField(L, idx, "x")) translator.Get(L, top + 1, out val.x);
            LuaAPI.lua_pop(L, 1);
            if (Utils.LoadField(L, idx, "y")) translator.Get(L, top + 1, out val.y);
            LuaAPI.lua_pop(L, 1);
            if (Utils.LoadField(L, idx, "z")) translator.Get(L, top + 1, out val.z);
            LuaAPI.lua_pop(L, 1);
        }
        public static bool Pack(IntPtr buff, int offset, Vector3 field) =>
            LuaAPI.xlua_pack_float3(buff, offset, field.x, field.y, field.z);
        public static bool UnPack(IntPtr buff, int offset, out Vector3 field)
        {
            field = default(Vector3);
            if (!LuaAPI.xlua_unpack_float3(buff, offset, out float x, out float y, out float z)) return false;
            field.x = x; field.y = y; field.z = z;
            return true;
        }
        public static void UnPack(ObjectTranslator translator, RealStatePtr L, int idx, out Ray val)
        {
            val = new Ray();
            int top = LuaAPI.lua_gettop(L);
            if (Utils.LoadField(L, idx, "origin")) { translator.Get(L, top + 1, out Vector3 o); val.origin = o; }
            LuaAPI.lua_pop(L, 1);
            if (Utils.LoadField(L, idx, "direction")) { translator.Get(L, top + 1, out Vector3 d); val.direction = d; }
            LuaAPI.lua_pop(L, 1);
        }
        public static bool Pack(IntPtr buff, int offset, Ray field) =>
            Pack(buff, offset, field.origin) && Pack(buff, offset + 12, field.direction);
        public static bool UnPack(IntPtr buff, int offset, out Ray field)
        {
            field = default(Ray);
            if (!UnPack(buff, offset, out Vector3 o) || !UnPack(buff, offset + 12, out Vector3 d)) return false;
            field.origin = o; field.direction = d;
            return true;
        }
        public static void UnPack(ObjectTranslator translator, RealStatePtr L, int idx, out Bounds val)
        {
            val = new Bounds();
            int top = LuaAPI.lua_gettop(L);
            if (Utils.LoadField(L, idx, "center")) { translator.Get(L, top + 1, out Vector3 c); val.center = c; }
            LuaAPI.lua_pop(L, 1);
            if (Utils.LoadField(L, idx, "size")) { translator.Get(L, top + 1, out Vector3 s); val.size = s; }
            LuaAPI.lua_pop(L, 1);
        }
        public static bool Pack(IntPtr buff, int offset, Bounds field) =>
            Pack(buff, offset, field.center) && Pack(buff, offset + 12, field.size);
        public static bool UnPack(IntPtr buff, int offset, out Bounds field)
        {
            field = default(Bounds);
            if (!UnPack(buff, offset, out Vector3 c) || !UnPack(buff, offset + 12, out Vector3 s)) return false;
            field.center = c; field.size = s;
            return true;
        }
    }

    internal sealed class XZLuaValues : ObjectTranslator.ValueBindings
    {
        internal static XZLuaValues For(ObjectTranslator translator) => (XZLuaValues)Installed(translator);
        internal static void Install(ObjectTranslator translator) { new XZLuaValues(translator).Publish(); }

        XZLuaValues(ObjectTranslator translator) : base(translator)
        {
            translator.RegisterPushAndGetAndUpdate<Vector2>(PushVector2, Get, UpdateVector2);
            RegisterPacked(typeof(Vector2), "x", 0, 8);
            RegisterPacked(typeof(Vector2), "y", 4, 8);
            translator.RegisterPushAndGetAndUpdate<Vector3>(PushVector3, Get, UpdateVector3);
            RegisterPacked(typeof(Vector3), "x", 0, 12);
            RegisterPacked(typeof(Vector3), "y", 4, 12);
            RegisterPacked(typeof(Vector3), "z", 8, 12);
            translator.RegisterPushAndGetAndUpdate<Ray>(PushRay, Get, UpdateRay);
            translator.RegisterPushAndGetAndUpdate<Bounds>(PushBounds, Get, UpdateBounds);
            translator.RegisterPushAndGetAndUpdate<Torture.EmptyEnum>(PushEmptyEnum, Get, UpdateEmptyEnum);
            // 0.2.19 P1-5: User custom codec that delegates LUA_TTABLE back to translator.GetObject (must NOT StackOverflow!)
            translator.RegisterPushAndGetAndUpdate<Torture.CustomTableBox>(
                (L, v) => { LuaAPI.lua_newtable(L); LuaAPI.xlua_pushasciistring(L, "A"); LuaAPI.xlua_pushinteger(L, v.A); LuaAPI.lua_rawset(L, -3); },
                (RealStatePtr L, int idx, out Torture.CustomTableBox v) => {
                    if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TTABLE)
                        v = (Torture.CustomTableBox)translator.GetObject(L, idx, typeof(Torture.CustomTableBox));
                    else
                        v = default;
                },
                (L, idx, v) => {});
        }

        int Vec2Id = -1, Vec3Id = -1, RayId = -1, BoundsId = -1, EmptyEnumId = -1, EmptyEnumRef = -1;
        public void PushVector2(RealStatePtr L, Vector2 val)
        {
            if (Vec2Id == -1) Vec2Id = Owner.GetTypeId(L, typeof(Vector2));
            if (WriteVector(L, 0, Vec2Id, new Vector3(val.x, val.y, 0f), 2)) return;
            IntPtr buff = LuaAPI.xlua_pushstruct(L, 8, Vec2Id);
            if (!CopyByValue.Pack(buff, 0, val.x) || !CopyByValue.Pack(buff, 4, val.y)) throw new Exception("pack Vector2 failed");
        }
        public void Get(RealStatePtr L, int index, out Vector2 val)
        {
            IntPtr packed = ReadPacked(L, index, Vec2Id, 8);
            if (packed != IntPtr.Zero)
            {
                CopyByValue.UnPack(packed, 0, out float px);
                CopyByValue.UnPack(packed, 4, out float py);
                val = new Vector2(px, py);
                return;
            }
            LuaTypes type = LuaAPI.lua_type(L, index);
            if (type == LuaTypes.LUA_TUSERDATA)
            {
                if (Vec2Id == -1) Vec2Id = Owner.GetTypeId(L, typeof(Vector2));
                if (ReadVector(L, index, 2, out float vx, out float vy, out _) != 0)
                {
                    val = new Vector2(vx, vy);
                    return;
                }
                IntPtr buff = LuaAPI.lua_touserdata(L, index);
                CopyByValue.UnPack(buff, 0, out float bx);
                CopyByValue.UnPack(buff, 4, out float by);
                val = new Vector2(bx, by);
            }
            else val = (Vector2)Cast(L, index, typeof(Vector2));
        }
        public void UpdateVector2(RealStatePtr L, int index, Vector2 val)
        {
            if (WriteVector(L, index, Vec2Id, new Vector3(val.x, val.y, 0f), 2)) return;
            IntPtr buff = LuaAPI.lua_touserdata(L, index);
            CopyByValue.Pack(buff, 0, val.x);
            CopyByValue.Pack(buff, 4, val.y);
        }

        // Mirrors exact fixed LuaWrapPusher.tpl.txt enum codegen (P1-3: EnumRef init OUTSIDE TypeID == -1!)
        public void PushEmptyEnum(RealStatePtr L, Torture.EmptyEnum val)
        {
            if (EmptyEnumId == -1) EmptyEnumId = Owner.GetTypeId(L, typeof(Torture.EmptyEnum));
            if (EmptyEnumRef == -1)
            {
                Utils.LoadCSTable(L, typeof(Torture.EmptyEnum));
                EmptyEnumRef = LuaAPI.luaL_ref(L, LuaAPI.xlua_get_registry_index());
            }
            if (LuaAPI.xlua_tryget_cachedud(L, (int)val, EmptyEnumRef) == 1) return;
            IntPtr buff = LuaAPI.xlua_pushstruct(L, 4, EmptyEnumId);
            CopyByValue.Pack(buff, 0, (int)val);
            LuaAPI.lua_getref(L, EmptyEnumRef);
            LuaAPI.lua_pushvalue(L, -2);
            LuaAPI.xlua_rawseti(L, -2, (int)val);
            LuaAPI.lua_pop(L, 1);
        }
        public void Get(RealStatePtr L, int index, out Torture.EmptyEnum val)
        {
            if (LuaAPI.lua_type(L, index) == LuaTypes.LUA_TUSERDATA)
            {
                if (EmptyEnumId == -1) EmptyEnumId = Owner.GetTypeId(L, typeof(Torture.EmptyEnum));
                if (LuaAPI.xlua_gettypeid(L, index) != EmptyEnumId) throw new Exception("invalid userdata for EmptyEnum");
                CopyByValue.UnPack(LuaAPI.lua_touserdata(L, index), 0, out int e);
                val = (Torture.EmptyEnum)e;
            }
            else val = (Torture.EmptyEnum)Cast(L, index, typeof(Torture.EmptyEnum));
        }
        public void UpdateEmptyEnum(RealStatePtr L, int index, Torture.EmptyEnum val)
        {
            if (LuaAPI.lua_type(L, index) == LuaTypes.LUA_TUSERDATA)
            {
                if (EmptyEnumId == -1) EmptyEnumId = Owner.GetTypeId(L, typeof(Torture.EmptyEnum));
                CopyByValue.Pack(LuaAPI.lua_touserdata(L, index), 0, (int)val);
            }
        }
        public void PushVector3(RealStatePtr L, Vector3 val)
        {
            if (Vec3Id == -1) Vec3Id = Owner.GetTypeId(L, typeof(Vector3));
            if (WriteVector(L, 0, Vec3Id, val, 3)) return;
            IntPtr buff = LuaAPI.xlua_pushstruct(L, 12, Vec3Id);
            if (!XZLuaPacked.Pack(buff, 0, val)) throw new Exception("pack Vector3 failed");
        }
        public void Get(RealStatePtr L, int index, out Vector3 val)
        {
            LuaTypes type = LuaAPI.lua_type(L, index);
            if (type == LuaTypes.LUA_TUSERDATA)
            {
                if (Vec3Id == -1) Vec3Id = Owner.GetTypeId(L, typeof(Vector3));
                if (ReadVector(L, index, 3, out float vx, out float vy, out float vz) != 0)
                {
                    val = new Vector3(vx, vy, vz);
                    return;
                }
                IntPtr buff = LuaAPI.lua_touserdata(L, index);
                if (!XZLuaPacked.UnPack(buff, 0, out val)) throw new Exception("unpack Vector3 failed");
            }
            else if (type == LuaTypes.LUA_TTABLE) XZLuaPacked.UnPack(Owner, L, index, out val);
            else val = (Vector3)Cast(L, index, typeof(Vector3));
        }
        public void UpdateVector3(RealStatePtr L, int index, Vector3 val)
        {
            if (WriteVector(L, index, Vec3Id, val, 3)) return;
            IntPtr buff = LuaAPI.lua_touserdata(L, index);
            XZLuaPacked.Pack(buff, 0, val);
        }

        public void PushRay(RealStatePtr L, Ray val)
        {
            if (RayId == -1) RayId = Owner.GetTypeId(L, typeof(Ray));
            IntPtr buff = LuaAPI.xlua_pushstruct(L, 24, RayId);
            XZLuaPacked.Pack(buff, 0, val);
        }
        public void Get(RealStatePtr L, int index, out Ray val)
        {
            LuaTypes t = LuaAPI.lua_type(L, index);
            if (t == LuaTypes.LUA_TTABLE) XZLuaPacked.UnPack(Owner, L, index, out val);
            else if (t == LuaTypes.LUA_TUSERDATA) XZLuaPacked.UnPack(LuaAPI.lua_touserdata(L, index), 0, out val);
            else val = (Ray)Cast(L, index, typeof(Ray));
        }
        public void UpdateRay(RealStatePtr L, int index, Ray val) {}

        public void PushBounds(RealStatePtr L, Bounds val)
        {
            if (BoundsId == -1) BoundsId = Owner.GetTypeId(L, typeof(Bounds));
            IntPtr buff = LuaAPI.xlua_pushstruct(L, 24, BoundsId);
            XZLuaPacked.Pack(buff, 0, val);
        }
        public void Get(RealStatePtr L, int index, out Bounds val)
        {
            LuaTypes t = LuaAPI.lua_type(L, index);
            if (t == LuaTypes.LUA_TTABLE) XZLuaPacked.UnPack(Owner, L, index, out val);
            else if (t == LuaTypes.LUA_TUSERDATA) XZLuaPacked.UnPack(LuaAPI.lua_touserdata(L, index), 0, out val);
            else val = (Bounds)Cast(L, index, typeof(Bounds));
        }
        public void UpdateBounds(RealStatePtr L, int index, Bounds val) {}
    }

    public sealed class XZLuaDelegateBridge : DelegateBridge
    {
        internal XZLuaDelegateBridge(int reference, LuaEnv env) : base(reference, env) {}

        public int __Gen_Delegate_Imp0(int p0, int p1)
        {
            lock (_envLock)
            {
                if (VmCalls.TryPair(luaEnv, errorFuncRef, luaReference, p0, p1, out var result)) return result;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                LuaAPI.xlua_pushinteger(L, p0);
                LuaAPI.xlua_pushinteger(L, p1);
                PCall(L, 2, 1, errFunc);
                int ret = LuaAPI.xlua_tointeger(L, errFunc + 1);
                LuaAPI.lua_settop(L, errFunc - 1);
                return ret;
            }
        }

        public void __Gen_Delegate_Imp1(int p0)
        {
            lock (_envLock)
            {
                if (VmCalls.TryNotify(luaEnv, errorFuncRef, luaReference, p0)) return;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                LuaAPI.xlua_pushinteger(L, p0);
                PCall(L, 1, 0, errFunc);
                LuaAPI.lua_settop(L, errFunc - 1);
            }
        }

        public int __Gen_Delegate_Imp2(string p0)
        {
            lock (_envLock)
            {
                if (VmCalls.Text(luaEnv, errorFuncRef, luaReference, p0, out var result)) return result;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                LuaAPI.lua_pushstring(L, p0);
                PCall(L, 1, 1, errFunc);
                int ret = LuaAPI.xlua_tointeger(L, errFunc + 1);
                LuaAPI.lua_settop(L, errFunc - 1);
                return ret;
            }
        }

        public Vector3 __Gen_Delegate_Imp3(Vector3 p0)
        {
            lock (_envLock)
            {
                if (VmCalls.Vector(luaEnv, errorFuncRef, luaReference, p0, out var result)) return result;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                ObjectTranslator translator = _translator;
                XZLuaValues.For(translator).PushVector3(L, p0);
                PCall(L, 1, 1, errFunc);
                translator.Get(L, errFunc + 1, out Vector3 ret);
                LuaAPI.lua_settop(L, errFunc - 1);
                return ret;
            }
        }

        public int __Gen_Delegate_Imp4(int p0)
        {
            lock (_envLock)
            {
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                LuaAPI.xlua_pushinteger(L, p0);
                PCall(L, 1, 1, errFunc);
                int ret = LuaAPI.xlua_tointeger(L, errFunc + 1);
                LuaAPI.lua_settop(L, errFunc - 1);
                return ret;
            }
        }

        public override Delegate GetDelegateByType(Type type)
        {
            if (type == typeof(Func<int, int, int>)) return new Func<int, int, int>(__Gen_Delegate_Imp0);
            if (type == typeof(Action<int>)) return new Action<int>(__Gen_Delegate_Imp1);
            if (type == typeof(Func<string, int>)) return new Func<string, int>(__Gen_Delegate_Imp2);
            if (type == typeof(Func<Vector3, Vector3>)) return new Func<Vector3, Vector3>(__Gen_Delegate_Imp3);
            if (type == typeof(Func<int, int>)) return new Func<int, int>(__Gen_Delegate_Imp4);
            return null;
        }
    }

    internal sealed class XZLuaModule : SignatureCalls
    {
        protected override int Protocol => ProtocolVersion;
        protected override void Find(ref Lookup request) {}
        protected override void Initialize(LuaEnv luaenv, ObjectTranslator translator)
        {
            XZLuaValues.Install(translator);
            translator.AddInterfaceBridgeCreator(typeof(Torture.ISampleBridge), SampleBridgeImpl.__Create);
        }
        protected override DelegateBridge NewBridge(int reference, LuaEnv env) => new XZLuaDelegateBridge(reference, env);
        protected override Dictionary<Type, IEnumerable<MethodInfo>> Extensions() => new Dictionary<Type, IEnumerable<MethodInfo>>();
        protected override bool ArrayGet(Type type, RealStatePtr L, ObjectTranslator translator, object obj, int index)
        {
            if (type == typeof(Vector3[]))
            {
                XZLuaValues.For(translator).PushVector3(L, ((Vector3[])obj)[index]);
                return true;
            }
            return false;
        }
        protected override bool ArraySet(Type type, RealStatePtr L, ObjectTranslator translator, object obj, int array_idx, int obj_idx)
        {
            if (type == typeof(Vector3[]))
            {
                XZLuaValues.For(translator).Get(L, obj_idx, out ((Vector3[])obj)[array_idx]);
                return true;
            }
            return false;
        }
    }

    public sealed class SampleBridgeImpl : LuaBase, Torture.ISampleBridge
    {
        public static LuaBase __Create(int reference, LuaEnv luaenv) => new SampleBridgeImpl(reference, luaenv);
        public SampleBridgeImpl(int reference, LuaEnv luaenv) : base(reference, luaenv) {}

        int Torture.ISampleBridge.Pair(int a, int b)
        {
            lock (_envLock)
            {
                if (VmCalls.Member(luaEnv, luaReference, "Pair", a, b, out var res)) return res;
                RealStatePtr L = _L;
                int err_func = LuaAPI.load_error_func(L, _errorFuncRef);
                LuaAPI.lua_getref(L, luaReference);
                LuaAPI.xlua_pushasciistring(L, "Pair");
                if (0 != LuaAPI.xlua_pgettable(L, -2)) luaEnv.ThrowExceptionFromError(err_func - 1);
                LuaAPI.lua_pushvalue(L, -2);
                LuaAPI.lua_remove(L, -3);
                LuaAPI.xlua_pushinteger(L, a);
                LuaAPI.xlua_pushinteger(L, b);
                if (0 != LuaAPI.lua_pcall(L, 3, 1, err_func)) luaEnv.ThrowExceptionFromError(err_func - 1);
                int ret = LuaAPI.xlua_tointeger(L, err_func + 1);
                LuaAPI.lua_settop(L, err_func - 1);
                return ret;
            }
        }

        int Torture.ISampleBridge.Value
        {
            get
            {
                lock (_envLock)
                {
                    RealStatePtr L = _L;
                    int oldTop = LuaAPI.lua_gettop(L);
                    LuaAPI.lua_getref(L, luaReference);
                    LuaAPI.xlua_pushasciistring(L, "Value");
                    if (0 != LuaAPI.xlua_pgettable(L, -2)) luaEnv.ThrowExceptionFromError(oldTop);
                    int ret = LuaAPI.xlua_tointeger(L, -1);
                    LuaAPI.lua_pop(L, 2);
                    return ret;
                }
            }
            set
            {
                lock (_envLock)
                {
                    RealStatePtr L = _L;
                    int oldTop = LuaAPI.lua_gettop(L);
                    LuaAPI.lua_getref(L, luaReference);
                    LuaAPI.xlua_pushasciistring(L, "Value");
                    LuaAPI.xlua_pushinteger(L, value);
                    if (0 != LuaAPI.xlua_psettable(L, -3)) luaEnv.ThrowExceptionFromError(oldTop);
                    LuaAPI.lua_pop(L, 1);
                }
            }
        }

        int Torture.ISampleBridge.this[int index]
        {
            get => index * 10;
            set {}
        }
    }
}

public static class ManagedTortureProgram
{
    static void Require(bool cond, string msg)
    {
        if (!cond) throw new Exception("MANAGED TORTURE FAIL: " + msg);
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static void RunKillSwitch(LuaEnv ksEnv)
    {
        ksEnv.DoString("function ks_pair(a, b) return a + b end; ks_itf = { Value = 1, Pair = function(self, a, b) return a * b end }");
        var ksPair = ksEnv.Global.Get<Func<int, int, int>>("ks_pair");
        var ksItf = ksEnv.Global.Get<Torture.ISampleBridge>("ks_itf");
        Require(ksPair(5, 6) == 11, "Kill-switch Pair failed");
        Require(ksItf.Pair(4, 5) == 20, "Kill-switch InterfaceBridge.Pair failed");
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static void RunMainSuites(LuaEnv env, bool expectInline, Dictionary<string, object> summary)
    {
        env.Alias(typeof(Type), "System.RuntimeType");
        var probe = new Torture.OverloadAndDefaultProbe();
        var unseen = new Torture.UnseenByLua();
        env.Global.Set("probe", probe);
        env.Global.Set("unseen", unseen);

            // M1: OverloadMethodWrap.Cost (float vs short/decimal, negative vs unsigned, Nullable<T>)
            var m1 = env.DoString(@"
                local p1 = probe:Pick(1.5)
                local p2 = probe:PickSign(-1)
                local p3 = probe:PickSign(5)
                local p4 = probe:PickNullable(42)
                local p5 = probe:PickNullable(nil)
                local p6 = probe:PickNullable('abcd')
                return p1, p2, p3, p4, p5, p6
            ");
            Require(Convert.ToInt32(m1[0]) == 2, "Pick(1.5) expected float overload (2), got " + m1[0]);
            Require(Convert.ToInt32(m1[1]) == 30, "PickSign(-1) expected int overload (30), got " + m1[1]);
            Require(Convert.ToInt32(m1[3]) == 42, "PickNullable(42) failed: " + m1[3]);
            Require(Convert.ToInt32(m1[5]) == 1004, "PickNullable('abcd') failed: " + m1[5]);
            summary["m1_overloads"] = $"{m1[0]},{m1[1]},{m1[2]},{m1[3]},{m1[4]},{m1[5]}";

            // M2: MethodDescription.Default (Nullable<T>, Enum, object, interface, string defaults)
            var m2 = env.DoString(@"
                local d0 = probe:Defaults()
                local d1 = probe:Defaults(11)
                local d2 = probe:Defaults(11, 22)
                local d3 = probe:Defaults(11, 22, CS.Torture.SampleEnum.Alpha)
                return d0, d1, d2, d3
            ");
            Require((string)m2[0] == "null|7|2|null|null|hi", "Defaults() mismatch: " + m2[0]);
            Require((string)m2[1] == "11|7|2|null|null|hi", "Defaults(11) mismatch: " + m2[1]);
            Require((string)m2[2] == "11|22|2|null|null|hi", "Defaults(11,22) mismatch: " + m2[2]);
            Require((string)m2[3] == "11|22|1|null|null|hi", "Defaults(11,22,Alpha) mismatch: " + m2[3]);
            summary["m2_defaults"] = $"{m2[0]};{m2[3]}";

            // M3: 8-thread concurrent DelegateBridge + forced Lua exceptions (THREAD_SAFE Monitor lock safety)
            env.DoString(@"
                function conc_pair(a, b) return a * 3 + b end
                function conc_notify(x) _G.__notify_acc = (_G.__notify_acc or 0) + x end
                function conc_text(s) return #s end
                function conc_vec(v) return CS.UnityEngine.Vector3(v.x + 1, v.y + 2, v.z + 3) end
                function conc_boom(x)
                    if (x % 2) == 1 then error('conc_err_' .. x) end
                    return x * 10
                end
            ");
            var fnPair = env.Global.Get<Func<int, int, int>>("conc_pair");
            var fnNotify = env.Global.Get<Action<int>>("conc_notify");
            var fnText = env.Global.Get<Func<string, int>>("conc_text");
            var fnVec = env.Global.Get<Func<Vector3, Vector3>>("conc_vec");
            var fnBoom = env.Global.Get<Func<int, int>>("conc_boom");

#if HOTFIX_ENABLE
            var bridgeObj = env.Global.Get<DelegateBridge>("conc_boom");
#endif
            int excCount = 0;
            int okCount = 0;
            var tasks = new Task[8];
            for (int t = 0; t < 8; t++)
            {
                int tid = t;
                tasks[t] = Task.Run(() =>
                {
                    for (int i = 0; i < 200; i++)
                    {
                        int r = fnPair(tid, i);
                        Require(r == tid * 3 + i, "conc_pair wrong result");
                        fnNotify(1);
                        Require(fnText("hello") == 5, "conc_text wrong result");
                        var vr = fnVec(new Vector3(1, 2, 3));
                        Require(vr.x == 2f && vr.y == 4f && vr.z == 6f, "conc_vec wrong result");
                        try
                        {
                            int br = fnBoom(i);
                            Require((i % 2) == 0 && br == i * 10, "conc_boom wrong ok result");
                            Interlocked.Increment(ref okCount);
                        }
                        catch (LuaException le)
                        {
                            Require((i % 2) == 1 && le.Message.Contains("conc_err_" + i), "conc_boom unexpected error: " + le.Message);
                            Interlocked.Increment(ref excCount);
                        }
#if HOTFIX_ENABLE
                        // Exercise DelegateBridge.InvokeSessionStart / Invoke / InvokeSessionEndWithResult under concurrent throws!
                        try
                        {
                            bridgeObj.InvokeSessionStart();
                            bridgeObj.InParam(i);
                            bridgeObj.Invoke(1);
                            int sessionRet = bridgeObj.InvokeSessionEndWithResult<int>();
                            Require((i % 2) == 0 && sessionRet == i * 10, "InvokeSession wrong ok result");
                        }
                        catch (LuaException le)
                        {
                            Require((i % 2) == 1 && le.Message.Contains("conc_err_" + i), "InvokeSession unexpected error: " + le.Message);
                        }
#endif
                    }
                });
            }
            Require(Task.WaitAll(tasks, TimeSpan.FromSeconds(20)), "DEADLOCK: 8-thread concurrent DelegateBridge timed out!");
            Require(okCount == 800 && excCount == 800, $"concurrent counts wrong: ok={okCount} exc={excCount}");
            var rawL = (IntPtr)typeof(LuaEnv).GetField("rawL", BindingFlags.NonPublic | BindingFlags.Instance).GetValue(env);
            Require(LuaAPI.lua_gettop(rawL) == 0, "Lua stack leaked after 8-thread concurrent exceptions: top=" + LuaAPI.lua_gettop(rawL));
            int notifyAcc = env.Global.Get<int>("__notify_acc");
            Require(notifyAcc == 1600, "notifyAcc mismatch: " + notifyAcc);
            summary["m3_threads"] = $"ok={okCount},exc={excCount},notify={notifyAcc},top=0";

            // M4: CS[obj:GetType()] on unseen type under strict _G guard
            var m4 = env.DoString(@"
                setmetatable(_G, {
                    __index = function(_, k) error('strict _G read: ' .. tostring(k)) end,
                    __newindex = function(_, k) error('strict _G write: ' .. tostring(k)) end
                })
                local cls = CS[unseen:GetType()]
                local p = cls.Ping()
                setmetatable(_G, nil)
                return p
            ");
            Require(Convert.ToInt32(m4[0]) == 909, "CS[unseen:GetType()].Ping() failed: " + m4[0]);
            summary["m4_cs_gettype"] = Convert.ToInt32(m4[0]);

            // M5: Ray / Bounds / Vector3 table codecs, v[0.0], structclone, genaccessor + STRICT xLua Vector3 semantics!
            var m5 = env.DoString(@"
                local rsum = probe:CheckRay({ origin = CS.UnityEngine.Vector3(1, 2, 3), direction = CS.UnityEngine.Vector3(0, 1, 0) })
                local bsum = probe:CheckBounds({ center = CS.UnityEngine.Vector3(1, 2, 3), size = CS.UnityEngine.Vector3(4, 5, 6) })
                local v = CS.UnityEngine.Vector3(1, 2, 3)
                v[0.0] = 9.25; v[1.0] = 8.5; v[2.0] = 7.75
                local vsum = v.x + v.y + v.z
                local c = xlua.structclone(v)
                local csum = c.x + c.y + c.z
                local g, s = xlua.genaccessor(0, 8)
                local gx = g(v)
                local ok_set, err_set = pcall(s, v, 42.0)
                return rsum, bsum, vsum, csum, gx, ok_set, tostring(err_set or ''), v.x
            ");
            Require(Math.Abs(Convert.ToDouble(m5[0]) - 7.0) < 1e-4, "CheckRay mismatch: " + m5[0]);
            Require(Math.Abs(Convert.ToDouble(m5[1]) - 21.0) < 1e-4, "CheckBounds mismatch: " + m5[1]);
            Require(Math.Abs(Convert.ToDouble(m5[2]) - 25.5) < 1e-4, "Vector3 v[0.0..2.0] mismatch: " + m5[2]);
            Require(Math.Abs(Convert.ToDouble(m5[3]) - 25.5) < 1e-4, "structclone mismatch: " + m5[3]);
            Require(Math.Abs(Convert.ToDouble(m5[4]) - 9.25) < 1e-4, "genaccessor read mismatch: " + m5[4]);
            if (expectInline)
            {
                Require(!(bool)m5[5] && ((string)m5[6]).Contains("XZLUA_INLINE_VECTORS") && ((string)m5[6]).Contains("XZLUA_BOXED_VECTORS"),
                    "Opt-in XZLUA_INLINE_VECTORS genaccessor setter did not emit guidance: " + m5[6]);
                summary["m5_mode"] = "inline";
            }
            else
            {
                Require((bool)m5[5] && Math.Abs(Convert.ToDouble(m5[7]) - 42.0) < 1e-4, "Boxed genaccessor setter failed: " + m5[6] + " v.x=" + m5[7]);
                // STRICT OFFICIAL xLua VECTOR3 SEMANTICS: Normalize(), Set(), Scale(), aliasing (a=v), structclone independence, ref Vector3!
                var xl = env.DoString(@"
                    local u = CS.UnityEngine.Vector3(3, 4, 0)
                    u:Normalize()
                    local nx, ny, nz = u.x, u.y, u.z
                    u:Set(7, 8, 9)
                    local sx, sy, sz = u.x, u.y, u.z
                    u:Scale(CS.UnityEngine.Vector3(2, 3, 4))
                    local kx, ky, kz = u.x, u.y, u.z
                    local alias = u
                    alias.x = 99
                    local ax = u.x
                    local cloned = xlua.structclone(u)
                    cloned.x = 123
                    local ux_after_clone, cx = u.x, cloned.x
                    probe:MutateRefVec(u)
                    local rx, ry, rz = u.x, u.y, u.z
                    return nx, ny, nz, sx, sy, sz, kx, ky, kz, ax, ux_after_clone, cx, rx, ry, rz
                ");
                Require(Math.Abs(Convert.ToDouble(xl[0]) - 0.6) < 1e-4 && Math.Abs(Convert.ToDouble(xl[1]) - 0.8) < 1e-4 && Math.Abs(Convert.ToDouble(xl[2])) < 1e-4,
                    $"xLua v:Normalize() did not mutate in place: ({xl[0]},{xl[1]},{xl[2]})");
                Require(Math.Abs(Convert.ToDouble(xl[3]) - 7.0) < 1e-4 && Math.Abs(Convert.ToDouble(xl[4]) - 8.0) < 1e-4 && Math.Abs(Convert.ToDouble(xl[5]) - 9.0) < 1e-4,
                    $"xLua v:Set(7,8,9) did not mutate in place: ({xl[3]},{xl[4]},{xl[5]})");
                Require(Math.Abs(Convert.ToDouble(xl[6]) - 14.0) < 1e-4 && Math.Abs(Convert.ToDouble(xl[7]) - 24.0) < 1e-4 && Math.Abs(Convert.ToDouble(xl[8]) - 36.0) < 1e-4,
                    $"xLua v:Scale(2,3,4) did not mutate in place: ({xl[6]},{xl[7]},{xl[8]})");
                Require(Math.Abs(Convert.ToDouble(xl[9]) - 99.0) < 1e-4, "xLua vector aliasing (a=v; a.x=99) failed: v.x=" + xl[9]);
                Require(Math.Abs(Convert.ToDouble(xl[10]) - 99.0) < 1e-4 && Math.Abs(Convert.ToDouble(xl[11]) - 123.0) < 1e-4,
                    $"xLua structclone independence failed: u.x={xl[10]} c.x={xl[11]}");
                Require(Math.Abs(Convert.ToDouble(xl[12]) - 109.0) < 1e-4 && Math.Abs(Convert.ToDouble(xl[13]) - 44.0) < 1e-4 && Math.Abs(Convert.ToDouble(xl[14]) - 66.0) < 1e-4,
                    $"xLua ref Vector3 writeback failed: ({xl[12]},{xl[13]},{xl[14]})");
                summary["m5_mode"] = "boxed_xlua";
            }
            summary["m5_structs"] = $"{m5[0]},{m5[1]},{m5[2]},{m5[3]},{m5[4]}";

            // M6: InterfaceBridge (VmCalls.Member, Property, Indexer)
            env.DoString(@"
                itf_obj = { Value = 55, Pair = function(self, a, b) return a * 10 + b end }
            ");
            var itf = env.Global.Get<Torture.ISampleBridge>("itf_obj");
            Require(itf.Pair(3, 4) == 34, "InterfaceBridge.Pair failed");
            Require(itf.Value == 55, "InterfaceBridge.Value get failed");
            itf.Value = 88;
            Require(itf.Value == 88, "InterfaceBridge.Value set failed");
            Require(itf[7] == 70, "InterfaceBridge indexer failed");
            summary["m6_interface"] = "34,88,70";

            // M7: Exception formatting + EnableNativeFastPath kill-switch toggle
            var m7 = env.DoString("local ok, err = pcall(function() return probe:Boom(9) end); return ok, tostring(err)");
            Require(!(bool)m7[0] && ((string)m7[1]).Contains("BoomCode=9"), "Boom exception mismatch: " + m7[1]);

            XZRuntimeOptions.EnableNativeFastPath = false;
            try
            {
                using (var ksEnv = new LuaEnv())
                {
                    RunKillSwitch(ksEnv);
                    GC.Collect();
                    GC.WaitForPendingFinalizers();
                    GC.Collect();
                    ksEnv.Tick();
                }
            }
            finally
            {
                XZRuntimeOptions.EnableNativeFastPath = true;
            }
            summary["m7_killswitch"] = "ok";

            // M10: 0.2.19 Adversarial Review Regressions (P1-3, P1-5, P2-2, P2-3, P2-6, P2-9)!
            var m10 = env.DoString(@"
                -- P2-2: Cost(nil, int?) MUST select NullPick(int?, int) = 143, NOT NullPick(double?, double) = 244!
                local np = probe:NullPick(nil, 42)
                -- P2-3: Optional `in` parameter with default literal
                local oi1 = probe:OptInParam()
                local oi2 = probe:OptInParam(10)
                -- P1-5: Custom codec delegating LUA_TTABLE back to GetObject must NOT StackOverflow!
                local cb = probe:SumCustomBox({ A = 11, B = 22 })
                -- P2-9: Boxed Vector2 ReadPacked + in-place Set + aliasing (when boxed)
                local v2 = CS.UnityEngine.Vector2(3, 4)
                local v2c = probe:CheckVec2(v2)
                return np, oi1, oi2, cb, v2c
            ");
            Require(Convert.ToInt32(m10[0]) == 143, "P2-2 REGRESSION: NullPick(nil, 42) chose wrong overload: " + m10[0]);
            Require(Convert.ToInt32(m10[1]) == 110 && Convert.ToInt32(m10[2]) == 20, "P2-3 REGRESSION: OptInParam failed: " + m10[1] + "," + m10[2]);
            Require(Convert.ToInt32(m10[3]) == 1122, "P1-5 REGRESSION: CustomTableBox failed: " + m10[3]);
            Require(Convert.ToInt32(m10[4]) == 34, "P2-9 REGRESSION: CheckVec2 failed: " + m10[4]);
            if (!expectInline)
            {
                var v2a = env.DoString(@"
                    local v2 = CS.UnityEngine.Vector2(1, 2)
                    v2:Set(5, 6)
                    local a2 = v2
                    a2.x = 77
                    return v2.x, v2.y
                ");
                Require(Math.Abs(Convert.ToDouble(v2a[0]) - 77.0) < 1e-4 && Math.Abs(Convert.ToDouble(v2a[1]) - 6.0) < 1e-4,
                    $"P2-9 REGRESSION: boxed Vector2 Set/aliasing failed: ({v2a[0]},{v2a[1]})");
            }
            // P1-3: Trigger EmptyEnum Get BEFORE first PushEmptyEnum (must NOT segfault with EnumRef == -1!)
            env.DoString("local ok = pcall(function() probe:CheckEmptyEnum(CS.UnityEngine.Vector3(1,2,3)) end)");
            env.Global.Set("empty_enum_val", (Torture.EmptyEnum)7);
            var eeRes = env.DoString("return probe:CheckEmptyEnum(empty_enum_val)");
            Require(Convert.ToInt32(eeRes[0]) == 7, "P1-3 REGRESSION: EmptyEnum Push after Get failed: " + eeRes[0]);
            summary["m10_review_0219"] = "143,110,20,1122,34,7";

            // M11: Code-Review 25-issue runtime regressions (#05, #09, #25)
            // #05: Numerical overload range checking (256 -> float:256, not truncated byte:0!)
            var ov25 = env.DoString(@"
                local P = CS.Torture.OverloadAndDefaultProbe
                return P.ByteOrFloatA(0), P.ByteOrFloatA(255), P.ByteOrFloatA(256), P.ByteOrFloatA(-1), P.ByteOrFloatA(256.0),
                       P.ByteOrFloatB(255), P.ByteOrFloatB(256),
                       P.SByteOrFloat(-128), P.SByteOrFloat(127), P.SByteOrFloat(-129), P.SByteOrFloat(128),
                       P.ShortOrFloat(32767), P.ShortOrFloat(32768), P.ShortOrFloat(-32769),
                       P.UShortOrFloat(65535), P.UShortOrFloat(65536), P.UShortOrFloat(-1),
                       P.UIntOrDouble(4294967295), P.UIntOrDouble(4294967296), P.UIntOrDouble(-1),
                       P.IntOrLong(2147483647), P.IntOrLong(2147483648),
                       P.OnlyByte(256)
            ");
            Require((string)ov25[0] == "byte:0" && (string)ov25[1] == "byte:255" &&
                    (string)ov25[2] == "float:256" && (string)ov25[3] == "float:-1" && (string)ov25[4] == "float:256",
                $"#05 REGRESSION ByteOrFloatA: {ov25[0]}, {ov25[1]}, {ov25[2]}, {ov25[3]}, {ov25[4]}");
            Require((string)ov25[5] == "byte:255" && (string)ov25[6] == "float:256",
                $"#05 REGRESSION ByteOrFloatB: {ov25[5]}, {ov25[6]}");
            Require((string)ov25[7] == "sbyte:-128" && (string)ov25[8] == "sbyte:127" &&
                    (string)ov25[9] == "float:-129" && (string)ov25[10] == "float:128",
                $"#05 REGRESSION SByteOrFloat: {ov25[7]}, {ov25[8]}, {ov25[9]}, {ov25[10]}");
            Require((string)ov25[11] == "short:32767" && (string)ov25[12] == "float:32768" && (string)ov25[13] == "float:-32769",
                $"#05 REGRESSION ShortOrFloat: {ov25[11]}, {ov25[12]}, {ov25[13]}");
            Require((string)ov25[14] == "ushort:65535" && (string)ov25[15] == "float:65536" && (string)ov25[16] == "float:-1",
                $"#05 REGRESSION UShortOrFloat: {ov25[14]}, {ov25[15]}, {ov25[16]}");
            Require((string)ov25[17] == "uint:4294967295" && (string)ov25[18] == "double:4294967296" && (string)ov25[19] == "double:-1",
                $"#05 REGRESSION UIntOrDouble: {ov25[17]}, {ov25[18]}, {ov25[19]}");
            Require((string)ov25[20] == "int:2147483647" && (string)ov25[21] == "long:2147483648",
                $"#05 REGRESSION IntOrLong: {ov25[20]}, {ov25[21]}");
            Require(Convert.ToInt32(ov25[22]) == 0, $"#05 REGRESSION OnlyByte compat wrap: {ov25[22]}");

            // #09: Type loaded BEFORE xlua.private_accessible must rebind private & mixed indexers (and idempotent repeat)
            var idxRes = env.DoString(@"
                local P = CS.Torture.PrivateIndexerTarget
                local x = P()
                -- Force class/instance metatable registration BEFORE private_accessible
                local pubBefore = x[1]
                xlua.private_accessible(P)
                local s1 = x:getSecret()
                local g1 = x[1]
                x[1] = 7
                local g2 = x[1]
                local s2 = x:getSecret()
                -- Repeated open must stay idempotent
                xlua.private_accessible(P)
                x[2] = 19
                local g3 = x[2]
                return pubBefore, s1, g1, g2, s2, g3
            ");
            Require(Convert.ToInt32(idxRes[0]) == 11 &&
                    Convert.ToInt32(idxRes[1]) == 4 &&
                    Convert.ToInt32(idxRes[2]) == 5 &&
                    Convert.ToInt32(idxRes[3]) == 8 &&
                    Convert.ToInt32(idxRes[4]) == 7 &&
                    Convert.ToInt32(idxRes[5]) == 21,
                $"#09 REGRESSION PrivateIndexer: {string.Join(",", idxRes)}");

            // #25: OP_SHR & constant-folded LUA_OPSHR with math.mininteger
            var shrRes = env.DoString(@"
                local n = math.mininteger
                return (1 >> n), (1 >> 0x8000000000000000), (-1 >> n), (16 >> 2)
            ");
            Require(Convert.ToInt64(shrRes[0]) == 0 && Convert.ToInt64(shrRes[1]) == 0 &&
                    Convert.ToInt64(shrRes[2]) == 0 && Convert.ToInt64(shrRes[3]) == 4,
                $"#25 REGRESSION OP_SHR mininteger: {string.Join(",", shrRes)}");
            summary["m11_review_25"] = "ov25_ok,priv_idx_ok,shr_ok";
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static void AttachAndTestHeldReject(LuaEnv env, Torture.OverloadAndDefaultProbe probe, bool useParamlessDispose)
    {
        env.DoString(@"
            evt_sum = 0
            local function cb(v) evt_sum = evt_sum + v end
            probe:OnHit('+', cb)
            held_fn = function(x) return x + 1 end
        ");
        var held = env.Global.Get<Func<int, int>>("held_fn");
        probe.FireHit(10);
        Require(env.Global.Get<int>("evt_sum") == 10, "Event fire before Dispose failed");
        bool disposeRejected = false;
        try
        {
            if (useParamlessDispose) env.Dispose();
            else env.Dispose(true);
        }
        catch (InvalidOperationException) { disposeRejected = true; }
        Require(disposeRejected, $"Dispose(paramless={useParamlessDispose}) did not reject while delegate bridge held!");
        // CRITICAL (#22 / P2-3): NEITHER Dispose() NOR Dispose(true) may prematurely detach events when rejecting!
        Require(probe.HasHitListeners, $"#22 REGRESSION: Dispose(paramless={useParamlessDispose}) detached events before rejecting!");
        probe.FireHit(5);
        Require(env.Global.Get<int>("evt_sum") == 15, $"Event stopped firing after rejected Dispose(paramless={useParamlessDispose})!");
        GC.KeepAlive(held);
    }

    static void TestReentrantEventRemoval(bool initialDuplicate)
    {
        var pub = new Torture.ReentrantEventPublisher();
        using (var env = new LuaEnv())
        {
            env.Global.Set("pub", pub);
            env.DoString(@"
                reent_cb = function(v) end
                reent_add = function() pub:E('+', reent_cb) end
            ");
            if (initialDuplicate)
            {
                env.DoString("pub:E('+', reent_cb); pub:E('+', reent_cb)");
                Require(pub.ListenerCount == 2, "#08 setup expected 2 duplicate listeners");
            }
            pub.OnRemoveHook = () => env.DoString("reent_add()");
            env.DoString("pub:E('-', reent_cb)");
            int expectedAfter = initialDuplicate ? 2 : 1;
            Require(pub.ListenerCount == expectedAfter, $"#08 expected {expectedAfter} listener(s) after reentrant remove, got {pub.ListenerCount}");
            env.DetachEvents();
            Require(pub.ListenerCount == 0, $"#08 REGRESSION: DetachEvents left {pub.ListenerCount} listener(s) (initialDup={initialDuplicate})!");
        }
        Require(pub.ListenerCount == 0, "#08 REGRESSION: Dispose left listeners attached!");
    }

    public static int Main(string[] args)
    {
        GC.KeepAlive(typeof(System.MonoType));
        string engineTag = args[0];
        bool expectInline = args[1] == "1";
        string outJson = args[2];

        DelegateBridge.Gen_Flag = true;
        var summary = new Dictionary<string, object>();

        {
            var env = new LuaEnv();
            RunMainSuites(env, expectInline, summary);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            GC.Collect();
            env.Tick();
            env.Dispose();
        }

        // M8: Event subscribe + Dispose ordering (BOTH Dispose() and Dispose(true) reject BEFORE DetachEvents! #22)
        //     + Reentrant remove subscribing in custom remove accessor (#08)
        foreach (bool useParamless in new[] { false, true })
        {
            var env = new LuaEnv();
            var probe = new Torture.OverloadAndDefaultProbe();
            env.Global.Set("probe", probe);
            AttachAndTestHeldReject(env, probe, useParamless);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            GC.Collect();
            env.Tick();
            env.Dispose();
            Require(!probe.HasHitListeners, $"Dispose() failed to detach event after full release (paramless={useParamless})!");
        }
        TestReentrantEventRemoval(initialDuplicate: false);
        TestReentrantEventRemoval(initialDuplicate: true);
        summary["m8_event_dispose"] = "15,detached,paramless_consistent,reentrant_ok";

        // M9: 16 sequential + 4 simultaneous LuaEnv churn & isolation
        for (int i = 0; i < 16; i++)
        {
            using (var e = new LuaEnv())
            {
                var r = e.DoString($"return {i} * 7 + 1");
                Require(Convert.ToInt32(r[0]) == i * 7 + 1, "Sequential LuaEnv churn failed at " + i);
            }
        }
        var envs = new LuaEnv[4];
        for (int i = 0; i < 4; i++)
        {
            envs[i] = new LuaEnv();
            envs[i].DoString($"env_id = {i + 100}");
        }
        for (int i = 0; i < 4; i++)
        {
            Require(envs[i].Global.Get<int>("env_id") == i + 100, "Simultaneous LuaEnv isolation failed!");
            envs[i].Dispose();
        }
        // P2-6: 8 threads calling LuaEnv.Dispose() concurrently MUST be strictly idempotent (zero InvalidOperationException)!
        for (int round = 0; round < 8; round++)
        {
            var raceEnv = new LuaEnv();
            raceEnv.DoString("x = 123");
            var barrier = new ManualResetEventSlim(false);
            var disposeTasks = new Task[8];
            for (int t = 0; t < 8; t++)
            {
                disposeTasks[t] = Task.Run(() =>
                {
                    barrier.Wait();
                    raceEnv.Dispose();
                });
            }
            barrier.Set();
            Require(Task.WaitAll(disposeTasks, TimeSpan.FromSeconds(10)), "P2-6 REGRESSION: concurrent LuaEnv.Dispose() deadlocked!");
        }
        summary["m9_churn"] = "16seq+4sim+8x8concDispose";

        File.WriteAllText(outJson, JsonSerializer.Serialize(summary, new JsonSerializerOptions { WriteIndented = true }));
        Console.WriteLine($"  [{engineTag}] ALL 9 LIVE MANAGED-NATIVE TORTURE SUITES PASSED! ({summary["m3_threads"]})");
        return 0;
    }
}
'''


def run_managed_torture(pkg_dir=None, plugins_dir=None, work=None):
    ed = csc_matrix.find_unity_editor_data()
    if ed is None:
        return {'skipped': True, 'reason': 'Unity 2022.3 Editor Roslyn/dotnet not found'}

    work_dir = Path(work) if work else (TEST_ROOT / 'managed-torture')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    if pkg_dir:
        pkg = Path(pkg_dir)
    else:
        pkg = funplus_upm.stage_managed_tree(work_dir / 'live-managed-pkg')
    dll_map = funplus_upm.resolve_win64_dlls(pkg_dir=pkg_dir, plugins_dir=plugins_dir)

    net6_dir = ed / 'NetCoreRuntime/shared/Microsoft.NETCore.App/6.0.21'
    check(net6_dir.is_dir(), f'Unity NetCoreRuntime 6.0.21 missing: {net6_dir}')
    net6_refs = sorted(
        p for p in net6_dir.glob('*.dll')
        if p.name.startswith(('System.', 'Microsoft.', 'netstandard', 'mscorlib'))
        and '.Native.' not in p.name
        and p.name != 'System.Private.CoreLib.dll'
    )
    net6_refs.insert(0, net6_dir / 'System.Private.CoreLib.dll')

    # 1. Compile UnityEngineShim.dll
    shim_cs = work_dir / 'UnityEngineShim.cs'
    shim_cs.write_text(UNITY_SHIM_CS, encoding='utf-8')
    rc, out, shim_dll = csc_matrix._run_csc(ed, work_dir, 'UnityEngineShim', [shim_cs], net6_refs, [])
    check(rc == 0, f'UnityEngineShim compile failed:\n{out}')

    # 2. Compile REAL XZLua.Runtime.dll against UnityEngineShim + .NET 6 (with THREAD_SAFE so fast VM + inline vectors + concurrent locks are ALL live!)
    runtime_cs = sorted((pkg / 'Runtime').rglob('*.cs'))
    defines = ['UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER',
               'THREAD_SAFE', 'NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1']
    rc, out, rt_dll = csc_matrix._run_csc(ed, work_dir, 'XZLua.Runtime', runtime_cs, [*net6_refs, shim_dll], defines)
    check(rc == 0, f'XZLua.Runtime (live net6) compile failed:\n{out}')

    # 3. Compile ManagedTortureApp.dll (SEPARATE assembly, NO InternalsVisibleTo!)
    app_cs = work_dir / 'ManagedTortureApp.cs'
    app_cs.write_text(TORTURE_APP_CS, encoding='utf-8')
    rc, out, app_dll = csc_matrix._run_csc(
        ed, work_dir, 'ManagedTortureApp', [app_cs],
        [*net6_refs, shim_dll, rt_dll], defines, target='exe',
    )
    check(rc == 0, f'ManagedTortureApp compile failed:\n{out}')
    (work_dir / 'ManagedTortureApp.runtimeconfig.json').write_text(RUNTIMECONFIG_NET6, encoding='utf-8')

    dotnet = ed / 'NetCoreRuntime/dotnet.exe'
    summaries = {}
    # Default builds enforce STRICT OFFICIAL xLua boxed Vector2/Vector3 semantics across D+, E1, and E2!
    for eng_id, tag, expect_inline in (('D+', 'bridge', 0), ('E1', 'aot', 0), ('E2', 'jit', 0)):
        src_dll = dll_map[tag]
        check(src_dll.is_file(), f'missing Win64 xlua.dll for {eng_id} ({tag}): {src_dll}')
        run_dir = work_dir / f'run-{tag}'
        run_dir.mkdir()
        for f in (shim_dll, rt_dll, app_dll, work_dir / 'ManagedTortureApp.runtimeconfig.json'):
            shutil.copy2(f, run_dir / f.name)
        shutil.copy2(src_dll, run_dir / 'xlua.dll')
        out_json = run_dir / 'summary.json'
        proc = subprocess.run(
            [str(dotnet), str(run_dir / 'ManagedTortureApp.dll'), tag, str(expect_inline), str(out_json)],
            cwd=run_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
        print(proc.stdout, end='', flush=True)
        check(proc.returncode == 0, f'ManagedTortureApp failed on {tag} (rc={proc.returncode}):\n{proc.stdout}')
        summaries[tag] = json.loads(out_json.read_text('utf-8'))

    # Strict 3-engine parity assertion (D+ == E1 == E2)!
    check(summaries['bridge'] == summaries['aot'] == summaries['jit'],
          f'3-ENGINE PARITY DRIFT!\nbridge={summaries["bridge"]}\naot={summaries["aot"]}\njit={summaries["jit"]}')
    print('  3-ENGINE LIVE MANAGED-NATIVE PARITY VERIFIED: D+ == E1 == E2 (100% IDENTICAL)!', flush=True)

    # 4. Also compile & run HOTFIX_ENABLE + THREAD_SAFE build to hammer DelegateBridge.InvokeSessionStart/Invoke
    #    across 8 concurrent threads throwing 800 concurrent Lua exceptions!
    hf_dir = work_dir / 'hotfix-session-run'
    hf_dir.mkdir()
    hf_defines = [*defines, 'HOTFIX_ENABLE']
    rc, out, hf_rt = csc_matrix._run_csc(ed, hf_dir, 'XZLua.Runtime', runtime_cs, [*net6_refs, shim_dll], hf_defines)
    check(rc == 0, f'XZLua.Runtime (HOTFIX_ENABLE) compile failed:\n{out}')
    rc, out, hf_app = csc_matrix._run_csc(ed, hf_dir, 'ManagedTortureApp', [app_cs],
                                          [*net6_refs, shim_dll, hf_rt], hf_defines, target='exe')
    check(rc == 0, f'ManagedTortureApp (HOTFIX_ENABLE) compile failed:\n{out}')
    shutil.copy2(shim_dll, hf_dir / shim_dll.name)
    (hf_dir / 'ManagedTortureApp.runtimeconfig.json').write_text(RUNTIMECONFIG_NET6, encoding='utf-8')
    aot_dll = dll_map['aot']
    shutil.copy2(aot_dll, hf_dir / 'xlua.dll')
    hf_json = hf_dir / 'summary.json'
    # Under HOTFIX_ENABLE, AllowFastVm=0 so vectors are boxed (expectInline=0).
    proc = subprocess.run(
        [str(dotnet), str(hf_app), 'aot-hotfix-8threads', '0', str(hf_json)],
        cwd=hf_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    print(proc.stdout, end='', flush=True)
    check(proc.returncode == 0, f'ManagedTortureApp (HOTFIX_ENABLE) failed (rc={proc.returncode}):\n{proc.stdout}')
    summaries['aot_hotfix_8threads'] = json.loads(hf_json.read_text('utf-8'))
    check(summaries['aot_hotfix_8threads'] == summaries['bridge'],
          f'HOTFIX_ENABLE semantic drift vs bridge!\n{summaries["aot_hotfix_8threads"]}\n!=\n{summaries["bridge"]}')

    # 5. Also compile & run opt-in XZLUA_INLINE_VECTORS build against E1 (aot) to prove inline zvec mode works cleanly!
    inl_dir = work_dir / 'inline-optin-run'
    inl_dir.mkdir()
    inl_defines = [*defines, 'XZLUA_INLINE_VECTORS']
    rc, out, inl_rt = csc_matrix._run_csc(ed, inl_dir, 'XZLua.Runtime', runtime_cs, [*net6_refs, shim_dll], inl_defines)
    check(rc == 0, f'XZLua.Runtime (XZLUA_INLINE_VECTORS) compile failed:\n{out}')
    rc, out, inl_app = csc_matrix._run_csc(ed, inl_dir, 'ManagedTortureApp', [app_cs],
                                           [*net6_refs, shim_dll, inl_rt], inl_defines, target='exe')
    check(rc == 0, f'ManagedTortureApp (XZLUA_INLINE_VECTORS) compile failed:\n{out}')
    shutil.copy2(shim_dll, inl_dir / shim_dll.name)
    (inl_dir / 'ManagedTortureApp.runtimeconfig.json').write_text(RUNTIMECONFIG_NET6, encoding='utf-8')
    shutil.copy2(aot_dll, inl_dir / 'xlua.dll')
    inl_json = inl_dir / 'summary.json'
    proc = subprocess.run(
        [str(dotnet), str(inl_app), 'aot-inline-optin', '1', str(inl_json)],
        cwd=inl_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    print(proc.stdout, end='', flush=True)
    check(proc.returncode == 0, f'ManagedTortureApp (XZLUA_INLINE_VECTORS) failed (rc={proc.returncode}):\n{proc.stdout}')
    summaries['aot_inline_optin'] = json.loads(inl_json.read_text('utf-8'))
    check(summaries['aot_inline_optin']['m5_mode'] == 'inline', 'opt-in XZLUA_INLINE_VECTORS did not activate inline mode')

    return {'skipped': False, 'ok': True, 'summaries': summaries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pkg', type=Path, default=None)
    parser.add_argument('--plugins', type=Path, default=None)
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    run_managed_torture(pkg_dir=args.pkg, plugins_dir=args.plugins, work=args.work)


if __name__ == '__main__':
    main()
