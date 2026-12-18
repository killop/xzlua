"""Real Unity 2022.3 Roslyn (csc.dll) cross-assembly & full macro matrix compiler gate.

Compiles the actual UPM package sources into separate assemblies matching Unity's
exact compilation boundaries (XZLua.Runtime.dll -> XZLua.Editor.dll / Assembly-CSharp.dll /
Game.Logic.dll with zero InternalsVisibleTo), across all supported Unity platforms,
BCL profiles (NetStandard 2.1 + .NET Framework 4.x), feature flags, GCM templates,
Hotfix CLI (XLUA_GENERAL + Mono.Cecil), and negative compile-time #error guards.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from freeze import ROOT, check
import funplus_upm
from workdirs import TEST_ROOT


def find_unity_editor_data():
    """Return Unity 2022.3 Editor/Data path or None if Unity is not installed."""
    candidates = []
    env_dir = os.environ.get('UNITY_EDITOR_DIR')
    if env_dir:
        p = Path(env_dir)
        candidates.append(p / 'Editor' / 'Data' if (p / 'Editor' / 'Data').is_dir() else p)
    for hub in (
        Path(r'C:\Program Files\Unity\Hub\Editor'),
        Path(r'C:\Program Files (x86)\Unity\Hub\Editor'),
        Path(r'C:\Program Files\Unity'),
    ):
        if hub.is_dir():
            for child in sorted(hub.iterdir(), reverse=True):
                if child.name.startswith('2022.3') and (child / 'Editor' / 'Data' / 'DotNetSdkRoslyn' / 'csc.dll').is_file():
                    candidates.append(child / 'Editor' / 'Data')
            if (hub / 'Editor' / 'Data' / 'DotNetSdkRoslyn' / 'csc.dll').is_file():
                candidates.append(hub / 'Editor' / 'Data')
    for ed in candidates:
        if (ed / 'DotNetSdkRoslyn' / 'csc.dll').is_file() and (ed / 'NetCoreRuntime' / 'dotnet.exe').is_file():
            return ed
    return None


def _bcl_refs(ed: Path, profile: str):
    if profile == 'netstandard21':
        refs = [ed / 'NetStandard/ref/2.1.0/netstandard.dll']
        refs.extend(sorted((ed / 'NetStandard/compat/2.1.0/shims/netstandard').glob('*.dll')))
        refs.extend(sorted((ed / 'NetStandard/compat/2.1.0/shims/netfx').glob('*.dll')))
        ext = ed / 'NetStandard/Extensions/2.0.0/System.Runtime.InteropServices.WindowsRuntime.dll'
        if ext.is_file():
            refs.append(ext)
        return refs
    if profile in ('unityjit', 'unityaot', 'net48'):
        sub = {
            'unityjit': 'MonoBleedingEdge/lib/mono/unityjit-win32',
            'unityaot': 'MonoBleedingEdge/lib/mono/unityaot-win32',
            'net48': 'MonoBleedingEdge/lib/mono/4.8-api',
        }[profile]
        base = ed / sub
        refs = sorted(base.glob('*.dll'))
        facades = base / 'Facades'
        if facades.is_dir():
            refs.extend(sorted(facades.glob('*.dll')))
        return refs
    raise ValueError(f'unknown BCL profile: {profile}')


def _unity_refs(ed: Path, include_editor: bool):
    ue_dir = ed / 'Managed/UnityEngine'
    refs = []
    for dll in sorted(ue_dir.glob('*.dll')):
        if dll.name.startswith('UnityEditor'):
            if include_editor:
                refs.append(dll)
        else:
            refs.append(dll)
    if include_editor:
        for extra in ('UnityEditor.Graphs.dll', 'Unity.CompilationPipeline.Common.dll'):
            p = ed / 'Managed' / extra
            if p.is_file():
                refs.append(p)
    return refs


def _run_csc(ed: Path, work: Path, name: str, sources, refs, defines, *,
             allow_unsafe=False, target='library'):
    dotnet = ed / 'NetCoreRuntime/dotnet.exe'
    csc = ed / 'DotNetSdkRoslyn/csc.dll'
    out_dll = work / f'{name}.dll'
    rsp = work / f'{name}.rsp'
    lines = [
        '/nologo',
        f'/target:{target}',
        f'"/out:{out_dll}"',
        '/langversion:9.0',
        '/nostdlib+',
        '/deterministic',
        '/nowarn:0162,0168,0169,0219,0414,0618,0649,1591',
    ]
    if allow_unsafe:
        lines.append('/unsafe')
    if defines:
        lines.append('/define:' + ';'.join(defines))
    seen = set()
    for r in refs:
        rp = str(Path(r).resolve())
        key = rp.lower()
        if key not in seen:
            seen.add(key)
            lines.append(f'"/reference:{rp}"')
    for s in sorted(sources):
        lines.append(f'"{Path(s).resolve()}"')
    rsp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    proc = subprocess.run(
        [str(dotnet), str(csc), '/noconfig', f'@{rsp}'],
        cwd=work,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    return proc.returncode, proc.stdout, out_dll


GAME_LOGIC_CS = r'''
using System;
using UnityEngine;
using XLua;

namespace Game.Logic
{
    public enum SampleEnum { None = 0, Alpha = 1, Beta = 2 }

    public struct SamplePod12
    {
        public int A;
        public int B;
        public int C;
    }

    public struct SampleTableStruct
    {
        public int Id;
        public string Tag;
    }

    public interface ISampleLuaBridge
    {
        int Pair(int a, int b);
        int Value { get; set; }
        event Action<int> OnTick;
        int this[int index] { get; set; }
    }

    public class SampleHero
    {
        public int Hp;
        public float Speed;
        public string Name;
        public Vector3 Pos;
        public int Add(int a, int b) => a + b;
        public void Notify(int x) { Hp += x; }
    }

    public static class SampleExtensions
    {
        public static int DoubleHp(this SampleHero hero) => hero.Hp * 2;
    }
}
'''

# Representative generated code emitted by LuaDelegateBridge, LuaInterfaceBridge,
# LuaRegister, LuaWrapPusher, PackUnpack, and SignatureGenerator compiled in
# Assembly-CSharp (SEPARATE assembly from XZLua.Runtime.dll with NO InternalsVisibleTo).
GEN_USER_ASSEMBLY_CS = r'''
using LuaAPI = XLua.LuaDLL.Lua;
using RealStatePtr = System.IntPtr;
using LuaCSFunction = XLua.LuaDLL.lua_CSFunction;

using System;
using System.Collections.Generic;
using System.Reflection;
using UnityEngine;
using Game.Logic;

namespace XLua
{
    internal sealed partial class XZLuaModule : SignatureCalls
    {
        protected override int Protocol => ProtocolVersion;
        protected override void Find(ref Lookup request) {}

        static void wrapInit0(LuaEnv luaenv, ObjectTranslator translator)
        {
#if GEN_CODE_MINIMIZE
            translator.DelayWrapLoader(typeof(Game.Logic.SampleEnum), CSObjectWrap.XZLuaEnumWrapGCM.__RegisterGameLogicSampleEnum);
#endif
        }

        protected override void Initialize(LuaEnv luaenv, ObjectTranslator translator)
        {
            XZLuaValues.Install(translator);
            wrapInit0(luaenv, translator);
            translator.AddInterfaceBridgeCreator(typeof(Game.Logic.ISampleLuaBridge), CSObjectWrap.GameLogicISampleLuaBridgeBridge.__Create);
        }

        delegate int __GEN_DELEGATE0(Game.Logic.SampleHero hero);
        protected override Dictionary<Type, IEnumerable<MethodInfo>> Extensions()
        {
            return new Dictionary<Type, IEnumerable<MethodInfo>>()
            {
                { typeof(Game.Logic.SampleHero), new List<MethodInfo>() { new __GEN_DELEGATE0(Game.Logic.SampleExtensions.DoubleHp).Method } },
            };
        }

        protected override DelegateBridge NewBridge(int reference, LuaEnv env) =>
            new XZLuaDelegateBridge(reference, env);

        protected override bool ArrayGet(Type type, RealStatePtr L, ObjectTranslator translator, object obj, int index)
        {
            if (type == typeof(UnityEngine.Vector3[]))
            {
                UnityEngine.Vector3[] array = obj as UnityEngine.Vector3[];
                XZLuaValues.For(translator).PushUnityEngineVector3(L, array[index]);
                return true;
            }
            if (type == typeof(Game.Logic.SampleEnum[]))
            {
                Game.Logic.SampleEnum[] array = obj as Game.Logic.SampleEnum[];
                XZLuaValues.For(translator).PushGameLogicSampleEnum(L, array[index]);
                return true;
            }
            return false;
        }

        protected override bool ArraySet(Type type, RealStatePtr L, ObjectTranslator translator, object obj, int array_idx, int obj_idx)
        {
            if (type == typeof(UnityEngine.Vector3[]))
            {
                UnityEngine.Vector3[] array = obj as UnityEngine.Vector3[];
                XZLuaValues.For(translator).Get(L, obj_idx, out array[array_idx]);
                return true;
            }
            if (type == typeof(Game.Logic.SampleEnum[]))
            {
                Game.Logic.SampleEnum[] array = obj as Game.Logic.SampleEnum[];
                XZLuaValues.For(translator).Get(L, obj_idx, out array[array_idx]);
                return true;
            }
            return false;
        }
    }

#if HOTFIX_ENABLE
    public sealed class XZLuaDelegateBridge : DelegateBridge
#else
    internal sealed class XZLuaDelegateBridge : DelegateBridge
#endif
    {
        internal XZLuaDelegateBridge(int reference, LuaEnv env) : base(reference, env) {}

        public int __Gen_Delegate_Imp0(int p0, int p1)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (_envLock)
            {
#endif
                if (VmCalls.TryPair(luaEnv, errorFuncRef, luaReference, p0, p1, out var result)) return result;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                try
                {
                    LuaAPI.xlua_pushinteger(L, p0);
                    LuaAPI.xlua_pushinteger(L, p1);
                    PCall(L, 2, 1, errFunc);
                    int __gen_ret = LuaAPI.xlua_tointeger(L, errFunc + 1);
                    return __gen_ret;
                }
                finally
                {
                    if (_rawL != RealStatePtr.Zero)
                        LuaAPI.lua_settop(L, errFunc - 1);
                }
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        public void __Gen_Delegate_Imp1(int p0)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (_envLock)
            {
#endif
                if (VmCalls.TryNotify(luaEnv, errorFuncRef, luaReference, p0)) return;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                LuaAPI.xlua_pushinteger(L, p0);
                PCall(L, 1, 0, errFunc);
                LuaAPI.lua_settop(L, errFunc - 1);
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        public int __Gen_Delegate_Imp2(string p0)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (_envLock)
            {
#endif
                if (VmCalls.Text(luaEnv, errorFuncRef, luaReference, p0, out var result)) return result;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                LuaAPI.lua_pushstring(L, p0);
                PCall(L, 1, 1, errFunc);
                int __gen_ret = LuaAPI.xlua_tointeger(L, errFunc + 1);
                LuaAPI.lua_settop(L, errFunc - 1);
                return __gen_ret;
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        public UnityEngine.Vector3 __Gen_Delegate_Imp3(UnityEngine.Vector3 p0)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (_envLock)
            {
#endif
                if (VmCalls.Vector(luaEnv, errorFuncRef, luaReference, p0, out var result)) return result;
                RealStatePtr L = _L;
                int errFunc = LuaAPI.pcall_prepare(L, errorFuncRef, luaReference);
                ObjectTranslator translator = _translator;
                XZLuaValues.For(translator).PushUnityEngineVector3(L, p0);
                PCall(L, 1, 1, errFunc);
                UnityEngine.Vector3 __gen_ret;
                translator.Get(L, errFunc + 1, out __gen_ret);
                LuaAPI.lua_settop(L, errFunc - 1);
                return __gen_ret;
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        public override Delegate GetDelegateByType(Type type)
        {
            if (type == typeof(Func<int, int, int>)) return new Func<int, int, int>(__Gen_Delegate_Imp0);
            if (type == typeof(Action<int>)) return new Action<int>(__Gen_Delegate_Imp1);
            if (type == typeof(Func<string, int>)) return new Func<string, int>(__Gen_Delegate_Imp2);
            if (type == typeof(Func<Vector3, Vector3>)) return new Func<Vector3, Vector3>(__Gen_Delegate_Imp3);
            return null;
        }
    }

    internal static class XZLuaPacked
    {
        public static void UnPack(ObjectTranslator translator, RealStatePtr L, int idx, out UnityEngine.Vector3 val)
        {
            val = new UnityEngine.Vector3();
            int top = LuaAPI.lua_gettop(L);
            if (Utils.LoadField(L, idx, "x")) translator.Get(L, top + 1, out val.x);
            LuaAPI.lua_pop(L, 1);
            if (Utils.LoadField(L, idx, "y")) translator.Get(L, top + 1, out val.y);
            LuaAPI.lua_pop(L, 1);
            if (Utils.LoadField(L, idx, "z")) translator.Get(L, top + 1, out val.z);
            LuaAPI.lua_pop(L, 1);
        }

        public static bool Pack(IntPtr buff, int offset, UnityEngine.Vector3 field) =>
            LuaAPI.xlua_pack_float3(buff, offset, field.x, field.y, field.z);

        public static bool UnPack(IntPtr buff, int offset, out UnityEngine.Vector3 field)
        {
            field = default(UnityEngine.Vector3);
            float x = 0f, y = 0f, z = 0f;
            if (!LuaAPI.xlua_unpack_float3(buff, offset, out x, out y, out z)) return false;
            field.x = x; field.y = y; field.z = z;
            return true;
        }
    }

    internal sealed class XZLuaValues : ObjectTranslator.ValueBindings
    {
        internal static XZLuaValues For(ObjectTranslator translator) => (XZLuaValues)Installed(translator);
        internal static void Install(ObjectTranslator translator) { new XZLuaValues(translator).Publish(); }

        XZLuaValues(ObjectTranslator translator) : base(translator)
        {
            translator.RegisterPushAndGetAndUpdate<UnityEngine.Vector3>(PushUnityEngineVector3, Get, UpdateUnityEngineVector3);
            RegisterPacked(typeof(UnityEngine.Vector3), "x", 0, 12);
            translator.RegisterPushAndGetAndUpdate<Game.Logic.SampleEnum>(PushGameLogicSampleEnum, Get, UpdateGameLogicSampleEnum);
            translator.RegisterCaster<Game.Logic.SampleTableStruct>(Get);
        }

        int UnityEngineVector3_TypeID = -1;
        public void PushUnityEngineVector3(RealStatePtr L, UnityEngine.Vector3 val)
        {
            if (UnityEngineVector3_TypeID == -1)
            {
                UnityEngineVector3_TypeID = Owner.GetTypeId(L, typeof(UnityEngine.Vector3));
                BindRecord(L, typeof(UnityEngine.Vector3), UnityEngineVector3_TypeID);
            }
            if (WriteVector(L, 0, UnityEngineVector3_TypeID, val, 3)) return;
            IntPtr buff = LuaAPI.xlua_pushstruct(L, 12, UnityEngineVector3_TypeID);
            if (!XZLuaPacked.Pack(buff, 0, val)) throw new Exception("pack fail");
        }

        public void Get(RealStatePtr L, int index, out UnityEngine.Vector3 val)
        {
            LuaTypes type = LuaAPI.lua_type(L, index);
            if (type == LuaTypes.LUA_TUSERDATA)
            {
                if (UnityEngineVector3_TypeID == -1)
                {
                    UnityEngineVector3_TypeID = Owner.GetTypeId(L, typeof(UnityEngine.Vector3));
                    BindRecord(L, typeof(UnityEngine.Vector3), UnityEngineVector3_TypeID);
                }
                if (ReadVector(L, index, 3, out float vx, out float vy, out float vz) != 0)
                {
                    val = new UnityEngine.Vector3(vx, vy, vz);
                    return;
                }
                IntPtr buff = LuaAPI.lua_touserdata(L, index);
                if (!XZLuaPacked.UnPack(buff, 0, out val)) throw new Exception("unpack fail");
            }
            else if (type == LuaTypes.LUA_TTABLE) XZLuaPacked.UnPack(Owner, L, index, out val);
            else val = (UnityEngine.Vector3)Cast(L, index, typeof(UnityEngine.Vector3));
        }

        public void UpdateUnityEngineVector3(RealStatePtr L, int index, UnityEngine.Vector3 val)
        {
            if (WriteVector(L, index, UnityEngineVector3_TypeID, val, 3)) return;
            IntPtr buff = LuaAPI.lua_touserdata(L, index);
            if (!XZLuaPacked.Pack(buff, 0, val)) throw new Exception("pack fail");
        }

        int GameLogicSampleEnum_TypeID = -1;
        int GameLogicSampleEnum_EnumRef = -1;
        public void PushGameLogicSampleEnum(RealStatePtr L, Game.Logic.SampleEnum val)
        {
            if (GameLogicSampleEnum_TypeID == -1)
            {
                GameLogicSampleEnum_TypeID = Owner.GetTypeId(L, typeof(Game.Logic.SampleEnum));
                if (GameLogicSampleEnum_EnumRef == -1)
                {
                    Utils.LoadCSTable(L, typeof(Game.Logic.SampleEnum));
                    GameLogicSampleEnum_EnumRef = LuaAPI.luaL_ref(L, RegistryIndex);
                }
            }
            if (LuaAPI.xlua_tryget_cachedud(L, (int)val, GameLogicSampleEnum_EnumRef) == 1) return;
            IntPtr buff = LuaAPI.xlua_pushstruct(L, 4, GameLogicSampleEnum_TypeID);
            if (!CopyByValue.Pack(buff, 0, (int)val)) throw new Exception("pack enum fail");
        }

        public void Get(RealStatePtr L, int index, out Game.Logic.SampleEnum val)
        {
            val = (Game.Logic.SampleEnum)Cast(L, index, typeof(Game.Logic.SampleEnum));
        }

        public void UpdateGameLogicSampleEnum(RealStatePtr L, int index, Game.Logic.SampleEnum val) {}

        public void Get(RealStatePtr L, int index, out Game.Logic.SampleTableStruct val)
        {
            LuaTypes type = LuaAPI.lua_type(L, index);
            if (type == LuaTypes.LUA_TUSERDATA) val = (Game.Logic.SampleTableStruct)FastGetCSObj(L, index);
            else val = new Game.Logic.SampleTableStruct();
        }
    }
}

namespace XLua.CSObjectWrap
{
    public class GameLogicISampleLuaBridgeBridge : LuaBase, Game.Logic.ISampleLuaBridge
    {
        public static LuaBase __Create(int reference, LuaEnv luaenv) => new GameLogicISampleLuaBridgeBridge(reference, luaenv);
        public GameLogicISampleLuaBridgeBridge(int reference, LuaEnv luaenv) : base(reference, luaenv) {}

        int Game.Logic.ISampleLuaBridge.Pair(int a, int b)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (_envLock)
            {
#endif
                if (VmCalls.Member(luaEnv, luaReference, "Pair", a, b, out var __xz_result)) return __xz_result;
                RealStatePtr L = _L;
                int err_func = LuaAPI.load_error_func(L, _errorFuncRef);
                LuaAPI.lua_getref(L, luaReference);
                LuaAPI.xlua_pushasciistring(L, "Pair");
                if (0 != LuaAPI.xlua_pgettable(L, -2)) luaEnv.ThrowExceptionFromError(err_func - 1);
                LuaAPI.lua_pushvalue(L, -2);
                LuaAPI.lua_remove(L, -3);
                LuaAPI.xlua_pushinteger(L, a);
                LuaAPI.xlua_pushinteger(L, b);
                int __gen_error = LuaAPI.lua_pcall(L, 3, 1, err_func);
                if (__gen_error != 0) luaEnv.ThrowExceptionFromError(err_func - 1);
                int __gen_ret = LuaAPI.xlua_tointeger(L, err_func + 1);
                LuaAPI.lua_settop(L, err_func - 1);
                return __gen_ret;
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        int Game.Logic.ISampleLuaBridge.Value
        {
            get { return 0; }
            set {}
        }

        event Action<int> Game.Logic.ISampleLuaBridge.OnTick
        {
            add {}
            remove {}
        }

        int Game.Logic.ISampleLuaBridge.this[int index]
        {
            get { return 0; }
            set {}
        }
    }
}
'''


def _render_template_check(pkg: Path, work: Path):
    """Instantiate LuaEnumWrapGCM.tpl.txt for BOTH <=20 and >20 field branches so Roslyn compiles every GCM branch."""
    import re
    tpl = (pkg / 'Editor/Template/LuaEnumWrapGCM.tpl.txt').read_text('utf-8-sig')
    head_end = tpl.index('<%ForEachCsList(types')
    header = re.sub(r'<%.*?%>', '', tpl[:head_end], flags=re.S)
    raw_body = tpl[head_end:]
    raw_body = raw_body[raw_body.index('%>') + 2:]
    raw_body = raw_body[:raw_body.rindex('<%end)%>')]

    def expand_branch(use_small: bool, vname: str):
        body = raw_body
        if use_small:
            body = re.sub(r'<%if #fields_to_gen <= 20 then%>([\s\S]*?)<%else%>[\s\S]*?<%end%>', r'\1', body)
        else:
            body = re.sub(r'<%if #fields_to_gen <= 20 then%>[\s\S]*?<%else%>([\s\S]*?)<%end%>', r'\1', body)
        body = body.replace('<%if #fields_to_gen > 0 then%>', '').replace('<%end%>', '')
        body = re.sub(
            r'<%\s*ForEachCsList\(fields,\s*function\(field\)\s*[\s\S]*?%>\s*([^\r\n]+RegisterObject[^\r\n]+)\s*<%end\)%>',
            lambda m: m.group(1)
                .replace('<%=field.Name%>', 'Alpha')
                .replace('<%=CsFullTypeName(type)%>', 'Game.Logic.SampleEnum')
                .replace('<%=UnK(field.Name)%>', 'Alpha'),
            body,
        )
        body = re.sub(
            r'<%\s*local is_first = true[\s\S]*?%><%=\(is_first and "" or "else "\)%>if \(([^\r\n]+)\)\s*\{([\s\S]*?)\}\s*<%[\s\S]*?end\)\s*%>',
            lambda m: 'if (' + m.group(1).replace('<%=field.Name%>', 'Alpha') + ') {' +
                      m.group(2)
                          .replace('<%=v_type_name%>', vname)
                          .replace('<%=CsFullTypeName(type)%>', 'Game.Logic.SampleEnum')
                          .replace('<%=UnK(field.Name)%>', 'Alpha') +
                      '} ',
            body,
        )
        body = body.replace('<%=v_type_name%>', vname)
        body = body.replace('<%=CsFullTypeName(type)%>', 'Game.Logic.SampleEnum')
        body = body.replace('<%=fields.Length + 1%>', '3')
        return body

    # Render small-enum (<=20 fields) and large-enum (>20 fields, TranslateToEnumToTop) into the same static class!
    small_body = expand_branch(True, 'GameLogicSampleEnum')
    large_body = expand_branch(False, 'GameLogicSampleEnum').replace(
        '__RegisterGameLogicSampleEnum', '__RegisterGameLogicSampleEnumLarge'
    ).replace(
        '__CastFromGameLogicSampleEnum', '__CastFromGameLogicSampleEnumLarge'
    )
    tail = tpl[tpl.rindex('<%end)%>') + len('<%end)%>'):]
    rendered = header + small_body + '\n' + large_body + tail
    check('<%' not in rendered and '%>' not in rendered, f'unexpanded template tags in GenEnumWrapGCM.cs:\n{rendered}')
    out = work / 'GenEnumWrapGCM.cs'
    out.write_text(rendered, encoding='utf-8')
    return out


def run_matrix(pkg_dir=None, work=None):
    ed = find_unity_editor_data()
    if ed is None:
        return {'skipped': True, 'reason': 'Unity 2022.3 Editor Roslyn csc.dll not found'}

    work_dir = Path(work) if work else (TEST_ROOT / 'csc-matrix')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    if pkg_dir:
        pkg = Path(pkg_dir)
    else:
        # Stage live HEAD managed sources so Tier-1 always compiles current edited runtime/patches/upm.
        pkg = funplus_upm.stage_managed_tree(work_dir / 'live-managed-pkg')
    check(pkg.is_dir(), f'missing UPM package directory: {pkg}')

    runtime_cs = sorted((pkg / 'Runtime').rglob('*.cs'))
    editor_cs = sorted((pkg / 'Editor').rglob('*.cs'))
    check(len(runtime_cs) >= 35, f'unexpected runtime .cs count: {len(runtime_cs)}')
    check(len(editor_cs) >= 8, f'unexpected editor .cs count: {len(editor_cs)}')

    game_logic_cs = work_dir / 'GameLogic.cs'
    game_logic_cs.write_text(GAME_LOGIC_CS, encoding='utf-8')
    gen_user_cs = work_dir / 'GenUserAssembly.cs'
    gen_user_cs.write_text(GEN_USER_ASSEMBLY_CS, encoding='utf-8')
    gcm_enum_cs = _render_template_check(pkg, work_dir)

    bcl_cache = {p: _bcl_refs(ed, p) for p in ('netstandard21', 'unityjit', 'unityaot', 'net48')}
    ue_player = _unity_refs(ed, include_editor=False)
    ue_editor = _unity_refs(ed, include_editor=True)

    # Positive matrix cases: (name, bcl_profile, editor, gen_user, defines, binary_assertions)
    # binary_assertions: tuple of (must_contain_bytes, must_not_contain_bytes) checked on XZLua.Runtime.dll
    cases = [
        ('editor_mono_netstandard21', 'netstandard21', True, True,
         ['UNITY_EDITOR', 'UNITY_EDITOR_WIN', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'], ()),
        ('editor_mono_net48', 'unityjit', True, True,
         ['UNITY_EDITOR', 'UNITY_EDITOR_WIN', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'], ()),
        ('editor_mono_hotfix', 'netstandard21', True, True,
         ['UNITY_EDITOR', 'UNITY_EDITOR_WIN', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'HOTFIX_ENABLE'], ()),
        ('editor_mono_gcm', 'netstandard21', True, True,
         ['UNITY_EDITOR', 'UNITY_EDITOR_WIN', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'GEN_CODE_MINIMIZE'], ()),
        ('editor_mono_dynamic_native', 'netstandard21', True, True,
         ['UNITY_EDITOR', 'UNITY_EDITOR_WIN', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'XZLUA_DYNAMIC_NATIVE'], ()),
        ('editor_macos_hotfix', 'netstandard21', True, False,
         ['UNITY_EDITOR', 'UNITY_EDITOR_OSX', 'UNITY_STANDALONE_OSX', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'HOTFIX_ENABLE'], ()),
        ('editor_linux_hotfix', 'netstandard21', True, False,
         ['UNITY_EDITOR', 'UNITY_EDITOR_LINUX', 'UNITY_STANDALONE_LINUX', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'HOTFIX_ENABLE'], ()),
        ('player_win64_il2cpp', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'],
         ((b'xzlua_il2cpp_get_pcall',), ())),
        ('player_win64_il2cpp_net4x', 'unityaot', False, True,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'],
         ((b'xzlua_il2cpp_get_pcall',), ())),
        ('player_win32_il2cpp', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_2022_3_OR_NEWER'],
         ((), (b'xzlua_il2cpp_get_pcall',))),
        ('player_win64_mono', 'netstandard21', False, True,
         ['UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'],
         ((), (b'xzlua_il2cpp_get_pcall',))),
        ('player_android_il2cpp', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_ANDROID', 'UNITY_2022_3_OR_NEWER'],
         ((b'xzlua_il2cpp_get_pcall',), ())),
        ('player_ios_il2cpp', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_IOS', 'UNITY_2022_3_OR_NEWER'],
         ((b'xzlua_il2cpp_get_pcall',), ())),
        ('player_macos_il2cpp', 'netstandard21', False, False,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_OSX', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'],
         ((b'xzlua_il2cpp_get_pcall',), ())),
        ('player_linux_il2cpp', 'netstandard21', False, False,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_LINUX', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'],
         ((b'xzlua_il2cpp_get_pcall',), ())),
        ('player_ps5_il2cpp', 'netstandard21', False, False,
         ['ENABLE_IL2CPP', 'UNITY_PS5', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'],
         ((b'xzlua_il2cpp_get_pcall',), ())),
        ('player_webgl_il2cpp', 'netstandard21', False, False,
         ['ENABLE_IL2CPP', 'UNITY_WEBGL', 'UNITY_2022_3_OR_NEWER'],
         ((), (b'xzlua_il2cpp_get_pcall',))),
        ('player_win64_il2cpp_boxed_vectors', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'XZLUA_BOXED_VECTORS'], ()),
        ('player_win64_il2cpp_inline_vectors', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'XZLUA_INLINE_VECTORS'], ()),
        ('player_win64_il2cpp_fresh_strings', 'netstandard21', False, False,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'XZLUA_FRESH_STRINGS'], ()),
        ('player_win64_il2cpp_hotfix_threadsafe', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'HOTFIX_ENABLE', 'THREAD_SAFE'], ()),
        ('player_win64_il2cpp_single_env_gcm', 'netstandard21', False, True,
         ['ENABLE_IL2CPP', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER', 'SINGLE_ENV', 'GEN_CODE_MINIMIZE'], ()),
    ]

    bcl_defines = {
        'netstandard21': ['NET_STANDARD', 'NET_STANDARD_2_0', 'NET_STANDARD_2_1'],
        'unityjit': ['NET_4_6', 'NET_UNITY_4_8'],
        'unityaot': ['NET_4_6', 'NET_UNITY_4_8'],
        'net48': ['NET_4_6', 'NET_UNITY_4_8'],
    }

    def run_case(spec):
        cname, bcl, is_editor, gen_user, defines, bin_asserts = spec
        full_defines = [*defines, *bcl_defines[bcl]]
        cdir = work_dir / cname
        cdir.mkdir(parents=True, exist_ok=True)
        base_refs = bcl_cache[bcl] + (ue_editor if is_editor else ue_player)
        # 1. XZLua.Runtime.dll
        rc, out, rt_dll = _run_csc(ed, cdir, 'XZLua.Runtime', runtime_cs, base_refs, full_defines)
        if rc != 0:
            return cname, False, f'XZLua.Runtime failed (rc={rc}):\n{out}'
        if bin_asserts:
            raw = rt_dll.read_bytes()
            must_have, must_not = bin_asserts
            for tok in must_have:
                if tok not in raw:
                    return cname, False, f'XZLua.Runtime.dll missing expected symbol {tok!r}'
            for tok in must_not:
                if tok in raw:
                    return cname, False, f'XZLua.Runtime.dll contains forbidden symbol {tok!r}'
        # 2. XZLua.Editor.dll (for Editor builds)
        if is_editor:
            rc, out, _ = _run_csc(ed, cdir, 'XZLua.Editor', editor_cs, [*base_refs, rt_dll], full_defines)
            if rc != 0:
                return cname, False, f'XZLua.Editor failed (rc={rc}):\n{out}'
        # 3. Separate user assemblies: Game.Logic.dll -> Assembly-CSharp.dll (NO InternalsVisibleTo!)
        if gen_user:
            rc, out, gl_dll = _run_csc(ed, cdir, 'Game.Logic', [game_logic_cs], [*base_refs, rt_dll], full_defines)
            if rc != 0:
                return cname, False, f'Game.Logic failed (rc={rc}):\n{out}'
            user_srcs = [gen_user_cs]
            if 'GEN_CODE_MINIMIZE' in full_defines:
                user_srcs.append(gcm_enum_cs)
            rc, out, _ = _run_csc(ed, cdir, 'Assembly-CSharp', user_srcs, [*base_refs, rt_dll, gl_dll], full_defines)
            if rc != 0:
                return cname, False, f'Assembly-CSharp (generated code) failed (rc={rc}):\n{out}'
        return cname, True, 'OK'

    results = {}
    failures = []
    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 4)) as pool:
        for cname, ok, detail in pool.map(run_case, cases):
            results[cname] = {'ok': ok, 'detail': detail if not ok else 'OK'}
            if not ok:
                failures.append((cname, detail))

    # Negative guards: USE_UNI_LUA and runtime XLUA_GENERAL must fail with CS1029 #error.
    for gname, gdef, expected_tok in (
        ('guard_use_uni_lua', ['USE_UNI_LUA', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'], 'USE_UNI_LUA'),
        ('guard_runtime_xlua_general', ['XLUA_GENERAL', 'UNITY_STANDALONE_WIN', 'UNITY_64', 'UNITY_2022_3_OR_NEWER'], 'XLUA_GENERAL'),
    ):
        gdir = work_dir / gname
        gdir.mkdir(parents=True, exist_ok=True)
        rc, out, _ = _run_csc(ed, gdir, 'XZLua.Runtime', runtime_cs, bcl_cache['netstandard21'] + ue_player, gdef)
        ok = (rc != 0) and ('CS1029' in out) and (expected_tok in out)
        results[gname] = {'ok': ok, 'detail': 'OK (blocked by CS1029)' if ok else f'rc={rc}\n{out}'}
        if not ok:
            failures.append((gname, results[gname]['detail']))

    # Standalone Hotfix CLI (Editor/Hotfix.cs under HOTFIX_ENABLE;XLUA_GENERAL + real Mono.Cecil).
    cecil_dir = ed / 'il2cpp/build/deploy'
    cecil_dlls = sorted(cecil_dir.glob('Mono.Cecil*.dll'))
    if cecil_dlls:
        hdir = work_dir / 'hotfix_cli_xlua_general'
        hdir.mkdir(parents=True, exist_ok=True)
        hotfix_cs = pkg / 'Editor/Hotfix.cs'
        rc, out, _ = _run_csc(
            ed, hdir, 'XLuaHotfixInject', [hotfix_cs],
            [*bcl_cache['net48'], *cecil_dlls],
            ['HOTFIX_ENABLE', 'XLUA_GENERAL'],
            target='exe',
        )
        ok = (rc == 0)
        results['hotfix_cli_xlua_general'] = {'ok': ok, 'detail': 'OK' if ok else f'rc={rc}\n{out}'}
        if not ok:
            failures.append(('hotfix_cli_xlua_general', results['hotfix_cli_xlua_general']['detail']))

    report = {
        'skipped': False,
        'unityEditorData': str(ed),
        'package': str(pkg),
        'total': len(results),
        'passed': sum(1 for v in results.values() if v['ok']),
        'failed': len(failures),
        'cases': results,
    }
    (work_dir / 'csc_matrix.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    if failures:
        summary = '\n\n'.join(f'=== FAIL: {name} ===\n{detail}' for name, detail in failures)
        raise RuntimeError(f'csc_matrix failed ({len(failures)}/{len(results)} cases):\n{summary}')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pkg', type=Path, default=None)
    parser.add_argument('--work', type=Path, default=None)
    args = parser.parse_args()
    rep = run_matrix(pkg_dir=args.pkg, work=args.work)
    if rep.get('skipped'):
        print('SKIPPED:', rep['reason'])
        return
    print(f'CSC MATRIX PASSED: {rep["passed"]}/{rep["total"]} cases ({rep["unityEditorData"]})')
    for k, v in rep['cases'].items():
        print(f'  [PASS] {k}: {v["detail"]}')


if __name__ == '__main__':
    main()
