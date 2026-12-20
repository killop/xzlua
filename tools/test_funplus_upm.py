"""Verify the unified single-package FunPlus UPM release (dist/0.2.36/com.funplus.xzlua)
and all 0.2.16-0.2.20 architectural hardening gates (16 KB Android + congruence, GLIBC <= 2.28 /
CXXABI <= 1.3.11 / no GLIBC_PRIVATE, +x, LF-only, deterministic POSIX tarball, transactional
engine switcher + SessionState + allow-list W^X guard + SetIncludeInBuildDelegate IL2CPP filter,
nested-block Lua scanner + PE reader without #if UNITY_EDITOR leak, in-DSO IL2CPP C++ exception
trampoline 0x7FF + ELF fail-closed 0x67F + XZ_NOINLINE zero stray .gcc_except_table, O(1) slot
backpointer retirement + freeobj(LUA_TUSERDATA) xzlua_udata_free, luaD_pcall protection, GC-rooted
clsRef + re-entrancy-safe two-phase native type publish + CS[obj:GetType()] support, GCM XZLuaModule
templates, C# preprocessor balance + UPM visibility linter, multi-asmdef Hotfix.cs, and full kill-switch).
"""
import json
from pathlib import Path
import re
import shutil
import struct
import tarfile
import unittest

import arm64_verify
import binary_gates
from freeze import ROOT, sha
import funplus_upm
import native
import package
import sources
import upm
from workdirs import scratch

DIST_DIR = ROOT / 'dist' / funplus_upm.VERSION
PKG_DIR = DIST_DIR / funplus_upm.NAME
PROOF = ROOT / 'reports/package/switch_verification.json'


class FunPlusUnifiedPackageTests(unittest.TestCase):
    def test_unified_package_structure_lf_and_three_engines_only(self):
        self.assertTrue(PKG_DIR.is_dir(), f'missing dist/{funplus_upm.VERSION}/com.funplus.xzlua')
        tarball = DIST_DIR / f'{funplus_upm.NAME}-{funplus_upm.VERSION}.tgz'
        cfg = funplus_upm.verify(PKG_DIR, tarball=tarball if tarball.is_file() else None)
        self.assertEqual(cfg['name'], 'com.funplus.xzlua')
        self.assertEqual(cfg['version'], funplus_upm.VERSION)
        xz = cfg['xzlua']
        self.assertEqual(xz['defaultEngine'], 'E1')
        self.assertEqual(list(xz['engines'].keys()), ['D+', 'E1', 'E2'])
        self.assertNotIn('D', xz['engines'])
        self.assertFalse((PKG_DIR / 'Plugins~/standard').exists())

        for eng_id in ('D+', 'E1', 'E2'):
            self.assertIn('Linux', xz['engines'][eng_id]['platforms'])

        val = json.loads((DIST_DIR / 'validation.json').read_text('utf8'))
        self.assertEqual(val['name'], 'com.funplus.xzlua')
        self.assertEqual(val['version'], funplus_upm.VERSION)
        self.assertEqual(xz['nativeInputs'], val['native']['inputs'])
        self.assertEqual(val['content'], upm.digest(upm.manifest(PKG_DIR)))

    def test_prebuilt_five_platform_binary_compliance_gates(self):
        # Tier-2 release gate: candidate package MUST match live HEAD native fingerprint & managed sources,
        # and pass real binary compliance across Win64, Android 16KB, iOS, macOS Universal2, and Linux GLIBC<=2.28.
        val = json.loads((DIST_DIR / 'validation.json').read_text('utf8'))
        self.assertEqual(val['native']['inputs'], sources.fingerprint())
        self.assertTrue(funplus_upm.verify_managed_sources_match_head(PKG_DIR)['ok'])
        for eng_id, tag in funplus_upm.ENGINES:
            base = PKG_DIR / 'Plugins~' / tag
            binary_gates.verify_win64_dll(base / 'x86_64/xlua.dll')
            arm64 = binary_gates.verify_android_so(base / 'Android/libs/arm64-v8a/libxlua.so', 'arm64')
            x64 = binary_gates.verify_android_so(base / 'Android/libs/x86_64/libxlua.so', 'x86_64')
            self.assertGreaterEqual(min(arm64['load_aligns']), 0x4000)
            self.assertGreaterEqual(min(x64['load_aligns']), 0x4000)

            linux_info = binary_gates.verify_linux_so(base / 'Linux/x86_64/libxlua.so', max_glibc=(2, 28))
            self.assertTrue(all(v <= (2, 28, 999) for v in linux_info['glibc_versions']))

            mac_info = binary_gates.verify_macos_bundle(base / 'macOS/xlua.bundle', expected_version=funplus_upm.VERSION)
            self.assertIn(binary_gates.CPU_TYPE_X86_64, mac_info['cpus'])
            self.assertIn(binary_gates.CPU_TYPE_ARM64, mac_info['cpus'])

            if eng_id in ('D+', 'E1'):
                binary_gates.verify_ios_archive(base / 'iOS/libxlua.a')
            else:
                self.assertFalse((base / 'iOS/libxlua.a').exists())

        # Active Runtime/Plugins matches default E1 with all 5 platform folders & strict .meta files.
        active = PKG_DIR / 'Runtime/Plugins'
        for rel in (
            'x86_64/xlua.dll',
            'Android/libs/arm64-v8a/libxlua.so',
            'Android/libs/x86_64/libxlua.so',
            'iOS/libxlua.a',
            'macOS/xlua.bundle',
            'Linux/x86_64/libxlua.so',
        ):
            self.assertTrue((active / rel).exists(), 'missing active plugin ' + rel)
            self.assertTrue(Path(str(active / rel) + '.meta').is_file(), 'missing .meta ' + rel)
            self.assertTrue((PKG_DIR / 'Plugins~/meta' / (rel + '.meta.tpl')).is_file(), 'missing .meta.tpl ' + rel)

        # Negative gate proof against historical 0.2.14 binaries (if present locally):
        old_pkg = ROOT / 'dist/0.2.14/com.funplus.xzlua'
        if old_pkg.is_dir():
            with self.assertRaisesRegex(ValueError, '16 KB'):
                binary_gates.verify_android_so(old_pkg / 'Plugins~/aot/Android/libs/arm64-v8a/libxlua.so', 'arm64')
            with self.assertRaisesRegex(ValueError, 'GLIBC'):
                binary_gates.verify_linux_so(old_pkg / 'Plugins~/aot/Linux/x86_64/libxlua.so', max_glibc=(2, 28))

    def test_upstream_versions_and_git_commit_ids_per_engine(self):
        prov = funplus_upm.load_upstream_provenance()
        cfg = json.loads((PKG_DIR / 'package.json').read_text('utf8'))
        manifest = json.loads((PKG_DIR / 'Plugins~/manifest.json').read_text('utf8'))

        self.assertEqual(prov['xlua']['version'], 'v2.1.16')
        self.assertEqual(prov['xlua']['commit'], 'e961a93675468fb402acbe34e42d4f559c89fc46')
        self.assertEqual(prov['zlua']['version'], '1.2.0')
        self.assertEqual(prov['zlua']['commit'], '53c47d025ab8005140623c429771083234f6bfbb')
        self.assertEqual(prov['zluavm']['commit'], '36385f975020b0196109441da81f17b7ab2ac6e4')

        for eng_id in ('D+', 'E1', 'E2'):
            pkg_eng = cfg['xzlua']['engines'][eng_id]
            man_eng = next(e for e in manifest['engines'] if e['id'] == eng_id)
            self.assertEqual(pkg_eng['compatibleXLua']['version'], prov['xlua']['version'])
            self.assertEqual(pkg_eng['compatibleXLua']['commit'], prov['xlua']['commit'])
            self.assertEqual(pkg_eng['referenceZLua']['version'], prov['zlua']['version'])
            self.assertEqual(pkg_eng['referenceZLua']['commit'], prov['zlua']['commit'])
            self.assertEqual(man_eng['xluaVersion'], prov['xlua']['version'])
            self.assertEqual(man_eng['xluaCommit'], prov['xlua']['commit'])
            self.assertEqual(man_eng['zluaVersion'], prov['zlua']['version'])
            self.assertEqual(man_eng['zluaCommit'], prov['zlua']['commit'])
            if eng_id in ('E1', 'E2'):
                self.assertEqual(pkg_eng['referenceZLua']['zluavmCommit'], prov['zluavm']['commit'])
                self.assertEqual(man_eng['zluavmCommit'], prov['zluavm']['commit'])
            else:
                self.assertEqual(man_eng['zluavmCommit'], '')

    def test_architectural_hardening_source_invariants(self):
        # Root Cause 1 & 2: Native C++ / C# bridge architectural invariants
        platform_h = (ROOT / 'native/platform.h').read_text('utf8')
        host_cpp = (ROOT / 'native/host.cpp').read_text('utf8')
        layout_cpp = (ROOT / 'native/layout.cpp').read_text('utf8')
        store_inl = (ROOT / 'native/native_store.inl').read_text('utf8')
        types_inl = (ROOT / 'native/native_types.inl').read_text('utf8')
        scalar_cs = (ROOT / 'native/ScalarHost.cs').read_text('utf8')
        layout_cs = (ROOT / 'native/Layout.cs').read_text('utf8')
        catalog_cs = (ROOT / 'runtime/MethodCatalog.cs').read_text('utf8')

        self.assertIn('GameAssembly.so', platform_h)
        self.assertIn('ensurePrx()', platform_h)
        self.assertIn('std::call_once', platform_h)
        self.assertIn('xzlua_il2cpp_class_init', host_cpp)
        self.assertIn('xzlua_il2cpp_object_new', host_cpp)
        self.assertIn('xzlua_il2cpp_type_object', host_cpp)
        self.assertIn('XZLUA_PROBE_EXC', host_cpp)
        self.assertIn('struct WatchedTableGuard', layout_cpp)
        self.assertIn('rawsetWatched(L,1);', layout_cpp)
        self.assertIn('retireCachedSlot', layout_cpp)
        self.assertIn('xzlua_retire_slot', layout_cpp)
        self.assertIn('xzlua_pool_clear', layout_cpp)
        self.assertIn('deregisterRoot', layout_cpp)
        self.assertIn('const uint32_t requiredMask = 0x67Fu;', layout_cpp)
        self.assertIn('const uint32_t requiredMask = 0x27Fu;', layout_cpp)
        self.assertIn('((mask & requiredMask) == requiredMask)', layout_cpp)
        self.assertIn('static void writeSlot', store_inl)
        self.assertIn('findFreeBit', store_inl)
        self.assertIn('!api.registerRoot(', store_inl)
        self.assertIn('kMaxCachedPages', store_inl)
        self.assertIn('findPublicDeclaredMethod', types_inl)
        self.assertIn('analyzeNativeType', types_inl)
        self.assertIn('publishNativeTypeLua', types_inl)
        self.assertIn('tryRegisterNativeTypeProtected', types_inl)
        self.assertIn('xzlua_native_action_fallback', types_inl)
        self.assertIn('clearRegistryEntryZeroAlloc', types_inl)
        self.assertIn('luaH_getstr(reg, fqnStr)', types_inl)
        self.assertIn('luaH_getint(reg, plan->typeId)', types_inl)
        self.assertNotIn('luaL_newmetatable(', types_inl)
        self.assertNotIn('p->objectStore.writeBox(typeObj);', types_inl)
        self.assertIn('!UNITY_2023_1_OR_NEWER', scalar_cs)
        self.assertIn('UNITY_STANDALONE_LINUX', scalar_cs)
        self.assertIn('TryGCHandleToUInt32', scalar_cs)
        self.assertIn('EnsureNativeAbiVerified', scalar_cs)
        self.assertIn('ThrowSentinel', scalar_cs)
        self.assertIn('abiProbeLock', scalar_cs)
        self.assertNotIn('static readonly bool nativeAbiVerified', scalar_cs)
        self.assertIn('if (!allFloat && !allInt) return IntPtr.Zero;', layout_cs)
        self.assertIn('TryNativeTypeById(state, typeId)', layout_cs)
        self.assertIn('RetireNativeSlot', layout_cs)
        self.assertIn('xzlua_retire_slot', layout_cs)
        self.assertIn('translator.NativeBindingActive', catalog_cs)
        cb_cs = (ROOT / 'runtime/CallbackSlots.cs').read_text('utf8')
        rel_idx = cb_cs.index('internal void ReleaseBindings()')
        self.assertLess(cb_cs.index('ShutdownNativeStorage();', rel_idx), cb_cs.index('objects.Clear();', rel_idx))

        # 0.2.17 R1-R6 runtime / bridge / unified architecture invariants
        guard_cpp = (ROOT / 'native/XZLuaIl2CppGuard.cpp').read_text('utf8')
        std_disp = (ROOT / 'native/standard_dispatch.inl').read_text('utf8')
        posix_sock = (ROOT / 'native/posix_usocket.c').read_text('utf8')
        vmcalls_cs = (ROOT / 'native/VMCalls.cs').read_text('utf8')
        aliases_cs = (ROOT / 'runtime/MethodAliases.cs').read_text('utf8')
        storage_cs = (ROOT / 'runtime/ObjectStorage.cs').read_text('utf8')
        binding_cs = (ROOT / 'runtime/Binding.cs').read_text('utf8')
        siggen_cs = (ROOT / 'runtime/Editor/SignatureGenerator.cs').read_text('utf8')
        player_cs = (ROOT / 'runtime/Editor/PlayerBindings.cs').read_text('utf8')
        patch003 = (ROOT / 'patches/003-shared-codecs.patch').read_text('utf8', errors='replace')
        patch004 = (ROOT / 'patches/004-native-layout.patch').read_text('utf8', errors='replace')
        patch005 = (ROOT / 'patches/005-demand-binding.patch').read_text('utf8', errors='replace')
        patch006 = (ROOT / 'patches/006-typed-input.patch').read_text('utf8', errors='replace')
        patch007 = (ROOT / 'patches/007-editor-player.patch').read_text('utf8', errors='replace')
        patch008 = (ROOT / 'patches/008-module.patch').read_text('utf8', errors='replace')
        binding_mod = (ROOT / 'runtime/BindingModule.cs').read_text('utf8')
        method_desc = (ROOT / 'runtime/MethodDescription.cs').read_text('utf8')
        std_hooks = (ROOT / 'native/standard_hooks.h').read_text('utf8')

        self.assertIn('xzlua_il2cpp_pcall', guard_cpp)
        self.assertIn('xzlua_il2cpp_get_pcall', guard_cpp)
        self.assertIn('xzlua_set_il2cpp_pcall', host_cpp)
        self.assertIn('runProtectedIl2Cpp', host_cpp)
        self.assertIn('runLocalFallbackIl2Cpp', host_cpp)
        self.assertIn('il2cpp_format_stack_trace', host_cpp)
        self.assertIn('il2cpp_format_stack_trace', platform_h)
        self.assertIn('char copy[sizeof(message)]', host_cpp)
        self.assertIn('xzlua_il2cpp_get_pcall', scalar_cs)
        self.assertIn('(UNITY_STANDALONE_WIN && UNITY_64)', scalar_cs)
        self.assertIn('AllowFastVm', scalar_cs)
        self.assertIn('SnapshotFastFlags()', scalar_cs)
        self.assertIn('0x400u', layout_cpp)
        self.assertIn('runLuaProtected', layout_cpp)
        self.assertIn('luaD_pcall(L,', layout_cpp)
        self.assertIn('xzlua_udata_free', layout_cpp)
        self.assertIn('xzlua_udata_free', std_hooks)
        self.assertIn('LUA_RIDX_GLOBALS', layout_cpp)
        self.assertNotIn('lua_getglobal(', layout_cpp)
        self.assertIn('xzlua_push_native_cls', layout_cpp)
        self.assertIn('plan->clsRef', layout_cpp)
        self.assertIn('p->runtimeTypeClass', layout_cpp)
        self.assertIn('p->freshStrings', layout_cpp)
        self.assertIn('xzlua_staged_lgc_guard', layout_cpp)
        self.assertIn('shapeBefore', layout_cpp)
        self.assertIn('reverse.removeIf(oldObj, index)', layout_cpp)
        self.assertIn('std::call_once', layout_cpp)
        self.assertIn('bool attachUdata(', store_inl)
        self.assertIn('XZObject **outUdata = nullptr', store_inl)
        self.assertIn('useRegisterRoot && api.registerRoot', store_inl)
        self.assertIn('takeUdata', store_inl)
        self.assertIn('drain(', store_inl)
        self.assertIn('reserveNativeTypeCommit', types_inl)
        self.assertIn('prepareCSParentTable', types_inl)
        self.assertIn('plan->clsRef = luaL_ref', types_inl)
        self.assertIn('p->runtimeTypeClass', types_inl)
        self.assertIn('p->freshStrings', types_inl)
        self.assertNotIn('lua_isstring(L, 2)', types_inl)
        self.assertIn('primaryAssembly', types_inl)
        self.assertIn('if (Write && ttisnil(entry))', std_disp)
        self.assertIn('xzlua_native_field_index', std_disp)
        self.assertIn('POLLNVAL', posix_sock)
        self.assertIn('ReserveMethodSlot', cb_cs)
        self.assertLess(cb_cs.index('fix_cs_functions.Add(new Slot(kind,value,name));'),
                        cb_cs.index('PushSlot(state,index);'))
        self.assertIn('ReserveMethodSlot', aliases_cs)
        self.assertIn('internal bool Adopting;', storage_cs)
        self.assertIn('#if USE_UNI_LUA', binding_cs)
        self.assertIn('#if XLUA_GENERAL', binding_cs)
        self.assertIn('#if UNITY_EDITOR && UNITY_2019_3_OR_NEWER && !XLUA_GENERAL', binding_cs)
        self.assertIn('DeferredNames = ResolvedNames = 0;', binding_cs)
        self.assertIn('ObjectTranslatorPool.Instance.ResetForPlayMode();', binding_cs)
        self.assertIn('Nullable.GetUnderlyingType(type)', binding_cs)
        self.assertIn('typeof(decimal)', binding_cs)
        self.assertIn('Enum.ToObject(target, value)', method_desc)
        self.assertNotIn('PtrToStringAnsi', catalog_cs)
        self.assertNotIn('RegisterCustom(', binding_mod)
        self.assertIn('!AllowFastVm', vmcalls_cs)
        self.assertIn('public static bool TryPair(', vmcalls_cs)
        self.assertIn('public static bool TryNotify(', vmcalls_cs)
        self.assertIn('xzlua_push_native_cls', layout_cs)
        self.assertIn('ProbeInlineVectors()', layout_cs)
        self.assertIn('#if XZLUA_INLINE_VECTORS && !XZLUA_BOXED_VECTORS', layout_cs)
        self.assertIn('UseInlineVectors', layout_cs)
        self.assertIn('if (row.Adopting) return true;', layout_cs)
        self.assertIn('if (Lua.lua_isnil(L, index)) return 0;', binding_cs)
        self.assertIn('if (type.IsByRef) type = type.GetElementType();', method_desc)
        self.assertIn('!((UNITY_STANDALONE_WIN && UNITY_64) || UNITY_STANDALONE_OSX', siggen_cs)
        self.assertIn('GetGenericParameterConstraints()', siggen_cs)
        self.assertIn('bool nativeOnly = false;', siggen_cs)
        self.assertIn('type.GetEvents(allDeclared).Length == 0', siggen_cs)
        self.assertIn('!extendedTypes.Contains(type)', siggen_cs)
        self.assertIn('!m.Name.StartsWith("add_"', siggen_cs)
        self.assertIn('NamedBuildTarget.Server', player_cs)
        self.assertIn('StandaloneBuildSubtarget.Server', player_cs)
        self.assertIn('LastBuildSubtarget', player_cs)
        self.assertIn('IPostprocessBuildWithReport', player_cs)
        self.assertIn('ConfigureIl2CppGuardPluginDelegate', player_cs)
        self.assertIn('text = text.Replace("\\r\\n", "\\n")', player_cs)
        self.assertIn('#if false', player_cs)
        self.assertIn('if (!DelegateBridge.Gen_Flag)', patch003)
        self.assertIn('customGetActive', patch003)
        self.assertIn('ExcludeNativeType(luaEnv.rawL, type)', patch004)
        self.assertNotIn('full_type_name ~= "UnityEngine.Vector2"', patch004)
        self.assertIn('AllowFastVm', patch004)
        self.assertIn('VmCalls.TryPair(', patch004)
        self.assertIn('VmCalls.TryNotify(', patch004)
        self.assertNotIn('_translator.AllowFastVm', patch004)
        self.assertIn('BindPrimitiveField(owner, field', patch005)
        self.assertIn('internal void ResetForPlayMode()', patch005)
        self.assertIn('LuaTypes.LUA_TUSERDATA', patch005)
        self.assertIn('DetachEvents();', patch006)
        self.assertIn('private volatile bool disposed = false;', patch006)
        self.assertIn('target == null && translator.TryCustomGet', patch006)
        self.assertIn('if (!initers.Contains(initer))', patch006)
        self.assertIn("if type(key) == 'userdata'", patch006)
        self.assertIn('PlayerBindings.LastBuildSubtarget', patch007)
        self.assertIn('XZLuaDelegateBridge', patch008)
        self.assertIn('Editor/Hotfix.cs', patch008)
        self.assertIn('Editor/Template/LuaRegisterGCM.tpl.txt', patch008)
        self.assertIn('Editor/Template/LuaEnumWrapGCM.tpl.txt', patch008)
        self.assertIn('canCallBridgeDirect ? injectModule.TryImport(generatedBridgeTypeDef) : null;', patch008)
        self.assertIn('resolverOfBridgeAssembly', patch008)
        self.assertIn('System.Environment.ExitCode = 1;', patch008)
        self.assertIn('System.Console.Error.WriteLine("Error:" + info);', patch008)
        self.assertIn('InMemory', patch008)
        self.assertIn('BeginErrorReadLine()', patch008)
        self.assertIn('UNITY_EDITOR_LINUX', patch008)
        self.assertIn('Monitor.Enter(luaEnv.luaEnvLock, ref lockTaken)', patch008)
        self.assertNotIn('|| generatedBridgeTypeDef.IsPublic', patch008)
        self.assertNotIn('cold_unity', patch008)
        # CI workflow chmod +x guard before --refresh-validation (P1-6)
        ci_yml = (ROOT / '.github/workflows/build-plugins.yml').read_text('utf8')
        chmod_pos = ci_yml.find('find "$PKG" -type f \\( -name \'*.so\'')
        refresh_pos = ci_yml.find('--refresh-validation "$PKG"')
        self.assertTrue(0 < chmod_pos < refresh_pos, 'build-plugins.yml must chmod +x Android .so BEFORE --refresh-validation')
        self.assertIn('xzlua_set_il2cpp_pcall', arm64_verify.REQUIRED_EXPORTS)
        self.assertIn('xzlua_push_native_cls', arm64_verify.REQUIRED_EXPORTS)

        # D+ & E1/E2 VM staging fixes (lgc.c/lgc.cpp xzlua_udata_free + marking, lvm.cpp hookmask + zvec[0.0..2], xlua.c)
        frozen_gc = (ROOT / 'native/zluavm/lgc.cpp').read_bytes()
        patched_gc = native.zluavm_gc(frozen_gc.decode('utf8'))
        self.assertIn('ZLUA_WATCH_XLUA | ZLUA_WATCH_SOURCE', patched_gc)
        self.assertIn('xzlua_udata_free(G(L), u);', patched_gc)
        self.assertIn('xzlua_staged_lgc_guard', patched_gc)
        self.assertEqual((ROOT / 'native/zluavm/lgc.cpp').read_bytes(), frozen_gc)
        patched_vm = native.zluavm_dispatch((ROOT / 'native/zluavm/lvm.cpp').read_text('utf8'))
        self.assertIn('const int needAnchor = (icCandidate || luaMtCandidate) && (GETARG_A(i) == GETARG_B(i));', patched_vm)
        self.assertIn('!L->hookmask && (G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_ADD)', patched_vm)
        self.assertIn('!L->hookmask && (G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_SUB)', patched_vm)
        self.assertIn('!L->hookmask && (G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_NEG)', patched_vm)
        self.assertIn('if (!L->hookmask && mt != NULL && zlua_ic_dispatchable(mt))', patched_vm)
        self.assertIn('if (tointeger(key, &idx)', patched_vm)
        patched_xlua = native.xlua_inline_vec_clone((ROOT / 'native/xlua/xlua.c').read_text('utf-8-sig'))
        self.assertIn('if (from == NULL)', patched_xlua)
        self.assertIn('zlua_try_read_zvec_any(L, 1, NULL, vals, &dims)', patched_xlua)
        self.assertIn('XZLUA_INLINE_VECTORS', patched_xlua)
        self.assertIn('XZLUA_BOXED_VECTORS', patched_xlua)
        with scratch() as tmp:
            t = Path(tmp)
            native.standard_sources(t)
            self.assertIn('xzlua_udata_free(G(L), gco2u(o));', (t / 'lgc.c').read_text('utf8'))
            # Standalone Assets assemble() must emit XZLuaIl2CppGuard.cpp.meta (WebGL-safe).
            fake_dll = t / 'xlua.dll'
            fake_dll.write_bytes(b'MZ')
            package.assemble(t / 'assets_pkg', fake_dll)
            gmeta = (t / 'assets_pkg/Assets/XLua/Src/XZLua/Native/XZLuaIl2CppGuard.cpp.meta').read_text('utf8')
            self.assertIn('Standalone: Win64\n', gmeta)
            self.assertNotIn('Standalone: Win\n', gmeta)
            self.assertIn('iPhone: iOS\n', gmeta)
            self.assertNotIn('CPU: ARM64', gmeta)
            self.assertTrue((t / 'assets_pkg/Assets/XLua/Src/XZLua/Native.meta').is_file())

        # Root Cause 4 & 5: UPM Editor Switcher, SettingsProvider & Lua Link Scanner invariants (live HEAD)
        ui_dir = ROOT / 'upm/Editor'
        settings_cs = (ui_dir / 'XZLuaSettings.cs').read_text('utf8')
        switcher_cs = (ui_dir / 'XZLuaEngineSwitcher.cs').read_text('utf8')
        provider_cs = (ui_dir / 'XZLuaSettingsProvider.cs').read_text('utf8')
        scanner_cs = (ui_dir / 'XZLuaLinkScanner.cs').read_text('utf8')

        self.assertIn('ProjectSettings/XZLuaSettings.json', settings_cs)
        self.assertIn('public string nativeInputs;', settings_cs)
        self.assertIn('TryParseLinkScanMode', settings_cs)
        self.assertIn('IsReadOnly()', settings_cs)
        self.assertIn('class XZLuaEngineBuildGuard : BuildPlayerProcessor', switcher_cs)
        self.assertNotIn('IPreprocessBuildWithReport', switcher_cs)
        self.assertIn('CopyEntryTransactional', switcher_cs)
        # P2-8: RestoreCachedMetaIfMissing must run BEFORE CopyEntryTransactional in ApplyEngine
        restore_idx = switcher_cs.find('RestoreCachedMetaIfMissing(root, item.pf.path, item.dst, backups);')
        copy_idx = switcher_cs.find('CopyEntryTransactional(item.src, item.dst, txToken, backups);')
        self.assertGreaterEqual(restore_idx, 0)
        self.assertGreaterEqual(copy_idx, 0)
        self.assertLess(restore_idx, copy_idx)
        # P1-8 & P3-4: XZLuaLinkScanner checks compiledEditorOnlyNames BEFORE hasTargetSet + handles ExtraData
        self.assertLess(scanner_cs.find('if (compiledEditorOnlyNames != null && compiledEditorOnlyNames.Contains(asmName))'),
                        scanner_cs.find('if (parsedPlayerAssemblies.Contains(asmName))'))
        self.assertIn('(heapSizes & 0x40)', scanner_cs)
        self.assertIn('PruneEmptyPluginAncestorDirs', switcher_cs)
        self.assertIn('IsHostNativePluginLoadedInProcess', switcher_cs)
        self.assertIn('_dyld_image_count', switcher_cs)
        self.assertIn('SessionState', switcher_cs)
        self.assertIn('AppliedRestartEditor', switcher_cs)
        self.assertIn('PermissionError', switcher_cs)
        self.assertIn('ResolveSafeSubPath', switcher_cs)
        self.assertIn('PlayerBindings.ConfigureIl2CppGuardPluginDelegate()', switcher_cs)
        player_bindings_cs = (ROOT / 'runtime/Editor/PlayerBindings.cs').read_text('utf8')
        self.assertIn('SetIncludeInBuildDelegate', player_bindings_cs)
        self.assertIn('IPostprocessBuildWithReport', player_bindings_cs)
        self.assertIn('parsedPlayerAssemblies', scanner_cs)
        self.assertIn('TrySaveSettings', provider_cs)
        self.assertIn('StringArraysEqual', provider_cs)
        self.assertIn('Refresh Status', provider_cs)
        self.assertIn('ignoreIfMissing=\\"1\\"', scanner_cs)
        self.assertIn('AppendBracketSegments', scanner_cs)
        self.assertIn('StripTopLevelAssemblyQualification', scanner_cs)
        self.assertIn('PeTypeDefReader', scanner_cs)
        self.assertIn('ResolveScopedAlias', scanner_cs)
        self.assertIn('ContainerKind.Table', scanner_cs)
        scanner_code = '\n'.join(l for l in scanner_cs.splitlines() if not l.lstrip().startswith('//'))
        self.assertNotIn('Generator.GetGenConfig', scanner_code)
        self.assertIn('t.IsVisible', scanner_cs)
        self.assertIn('IUnityLinkerProcessor', scanner_cs)

    def test_binary_gates_fail_closed_synthetic(self):
        def make_elf64(*, e_type=binary_gates.ET_DYN, machine=binary_gates.EM_X86_64,
                       load_segs=None, verneed_names=None, verneed_sh_info=1, strip_sections=False):
            if load_segs is None:
                load_segs = [(0x0, 0x0, 0x4000)]
            buf = bytearray(64)
            buf[0:4] = b'\x7fELF'
            buf[4] = 2
            buf[5] = 1
            buf[6] = 1
            struct.pack_into('<HH', buf, 16, e_type, machine)
            phoff = len(buf)
            for p_offset, p_vaddr, p_align in load_segs:
                buf += struct.pack('<IIQQQQQQ', binary_gates.PT_LOAD, 5, p_offset, p_vaddr, p_vaddr, 0x100, 0x100, p_align)
            sections = []
            if not strip_sections:
                sections.append((0, 0, 0, 0, 0))  # SHT_NULL
                if verneed_names:
                    strtab_off = len(buf)
                    strtab = bytearray(b'\x00')
                    offsets = []
                    for name in verneed_names:
                        offsets.append(len(strtab))
                        strtab += name.encode('ascii') + b'\x00'
                    buf += strtab
                    sections.append((3, strtab_off, len(strtab), 0, 0))  # SHT_STRTAB = idx 1
                    vn_off = len(buf)
                    # Elf64_Verneed header (16B) followed by N Elf64_Vernaux entries (16B each)
                    buf += struct.pack('<HHIII', 1, len(offsets), 0, 16, 0)
                    for idx, name_off in enumerate(offsets):
                        vna_next = 16 if idx + 1 < len(offsets) else 0
                        buf += struct.pack('<IHHII', 0, 0, idx + 2, name_off, vna_next)
                    vn_size = len(buf) - vn_off
                    sections.append((binary_gates.SHT_GNU_VERNEED, vn_off, vn_size, 1, verneed_sh_info))
            shoff = len(buf) if sections else 0
            for sh_type, sh_offset, sh_size, sh_link, sh_info in sections:
                buf += struct.pack('<IIQQQQIIQQ', 0, sh_type, 0, 0, sh_offset, sh_size, sh_link, sh_info, 8, 0)
            struct.pack_into('<Q', buf, 32, phoff)
            struct.pack_into('<Q', buf, 40, shoff)
            struct.pack_into('<HHHH', buf, 54, 56, len(load_segs), 64, len(sections))
            return bytes(buf)

        def make_ar(members):
            out = bytearray(b'!<arch>\n')
            for name, payload in members:
                hdr = f'{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(payload):<10}`\n'.encode('ascii')
                out += hdr + payload
                if len(payload) % 2 == 1:
                    out += b'\n'
            return bytes(out)

        with scratch() as tmp:
            root = Path(tmp)
            # 1. Linux ELF64: sh_info == 0 MUST still walk vn_next and catch GLIBC_2.38!
            p = root / 'shinfo0.so'
            p.write_bytes(make_elf64(verneed_names=['GLIBC_2.38'], verneed_sh_info=0))
            with self.assertRaisesRegex(ValueError, 'GLIBC'):
                binary_gates.verify_linux_so(p)

            # 2. Linux ELF64: GLIBC_PRIVATE and CXXABI_1.3.13 must be rejected; GLIBC_2.28 + CXXABI_1.3.11 passes.
            p.write_bytes(make_elf64(verneed_names=['GLIBC_2.28', 'GLIBC_PRIVATE']))
            with self.assertRaisesRegex(ValueError, 'GLIBC_PRIVATE'):
                binary_gates.verify_linux_so(p)
            p.write_bytes(make_elf64(verneed_names=['GLIBC_2.28', 'CXXABI_1.3.13']))
            with self.assertRaisesRegex(ValueError, 'CXXABI'):
                binary_gates.verify_linux_so(p)
            p.write_bytes(make_elf64(verneed_names=['GLIBC_2.28', 'GLIBCXX_3.4.25', 'CXXABI_1.3.11']))
            binary_gates.verify_linux_so(p)

            # 3. Linux ELF64: stripped section headers and ET_REL must fail closed.
            p.write_bytes(make_elf64(strip_sections=True))
            with self.assertRaisesRegex(ValueError, 'SHT_GNU_VERNEED'):
                binary_gates.verify_linux_so(p)
            p.write_bytes(make_elf64(e_type=1, verneed_names=['GLIBC_2.28']))
            with self.assertRaisesRegex(ValueError, 'ET_DYN'):
                binary_gates.verify_linux_so(p)

            # 4. Android ELF64: 16 KB congruence mismatch, non-power-of-2 align, bad arch must fail.
            pa = root / 'android.so'
            pa.write_bytes(make_elf64(machine=binary_gates.EM_AARCH64, load_segs=[(0x1000, 0x2000, 0x4000)]))
            with self.assertRaisesRegex(ValueError, 'congruence'):
                binary_gates.verify_android_so(pa, 'arm64')
            pa.write_bytes(make_elf64(machine=binary_gates.EM_AARCH64, load_segs=[(0x0, 0x0, 0x5000)]))
            with self.assertRaisesRegex(ValueError, '16 KB'):
                binary_gates.verify_android_so(pa, 'arm64')
            with self.assertRaisesRegex(ValueError, 'unsupported Android arch'):
                binary_gates.verify_android_so(pa, 'mips')

            # 5. Win64 PE: .exe (missing IMAGE_FILE_DLL) and PE32 (0x10B) must fail.
            pe = bytearray(0x100)
            pe[0:2] = b'MZ'
            struct.pack_into('<I', pe, 0x3C, 0x80)
            pe[0x80:0x84] = b'PE\x00\x00'
            struct.pack_into('<H', pe, 0x84, binary_gates.IMAGE_FILE_MACHINE_AMD64)
            struct.pack_into('<HH', pe, 0x94, 0x20, 0x0002)  # EXE, not DLL
            struct.pack_into('<H', pe, 0x98, binary_gates.PE32_PLUS_MAGIC)
            pw = root / 'notdll.dll'
            pw.write_bytes(bytes(pe))
            with self.assertRaisesRegex(ValueError, 'IMAGE_FILE_DLL'):
                binary_gates.verify_win64_dll(pw)
            struct.pack_into('<HH', pe, 0x94, 0x20, binary_gates.IMAGE_FILE_DLL)
            struct.pack_into('<H', pe, 0x98, 0x10B)  # PE32 instead of PE32+
            pw.write_bytes(bytes(pe))
            with self.assertRaisesRegex(ValueError, 'PE32\\+'):
                binary_gates.verify_win64_dll(pw)

            # 6. iOS & PS5 archives: verify Mach-O ARM64 vs ELF64 x86_64 member enforcement.
            macho_arm64 = struct.pack('<IIII', binary_gates.MH_MAGIC_64, binary_gates.CPU_TYPE_ARM64, 0, 1) + b'\x00' * 16
            elf_x64_obj = make_elf64(e_type=1, machine=binary_gates.EM_X86_64, load_segs=[], strip_sections=True)
            ios_ok = root / 'ios_ok.a'
            ios_ok.write_bytes(make_ar([('a.o/', macho_arm64)]))
            binary_gates.verify_ios_archive(ios_ok)
            ps5_ok = root / 'ps5_ok.a'
            ps5_ok.write_bytes(make_ar([('a.o/', elf_x64_obj)]))
            binary_gates.verify_ps5_archive(ps5_ok)
            with self.assertRaisesRegex(ValueError, 'Mach-O'):
                binary_gates.verify_ios_archive(ps5_ok)
            with self.assertRaisesRegex(ValueError, 'ELF'):
                binary_gates.verify_ps5_archive(ios_ok)

    def test_overlay_supports_non_default_meta_tpl_and_blocks_e2_wx(self):
        with scratch() as tmp:
            root = Path(tmp)
            pkg = root / funplus_upm.NAME
            shutil.copytree(PKG_DIR, pkg)

            ios_bin = root / 'libxlua-ios.a'
            ios_bin.write_bytes(b'!<arch>\n' + b'fake-ios-archive-payload' * 4)
            ps5_bin = root / 'libxlua-ps5.a'
            ps5_bin.write_bytes(b'!<arch>\n' + b'fake-ps5-archive-payload' * 4)
            mac_bundle = root / 'xlua.bundle'
            (mac_bundle / 'Contents/MacOS').mkdir(parents=True)
            (mac_bundle / 'Contents/MacOS/xlua').write_bytes(b'fake-macho')
            (mac_bundle / 'Contents/Info.plist').write_text('<plist/>', encoding='utf8')

            # Default check_binaries=True MUST reject invalid binaries BEFORE mutating pkg!
            before_digest = upm.digest(upm.manifest(pkg))
            with self.assertRaises(ValueError):
                funplus_upm.overlay(pkg, 'E1', 'ios-arm64', ios_bin)
            self.assertEqual(upm.digest(upm.manifest(pkg)), before_digest)

            # E2 on W^X platforms must be rejected deterministically.
            for target, path in [('ios-arm64', ios_bin), ('ps5', ps5_bin)]:
                with self.assertRaisesRegex(ValueError, 'W\\^X'):
                    funplus_upm.overlay(pkg, 'E2', target, path, check_binaries=False)

            # Overlaying a NON-default engine (D+ ps5) MUST still populate Plugins~/meta/PS5/libxlua.a.meta.tpl!
            funplus_upm.overlay(pkg, 'D+', 'ps5', ps5_bin, check_binaries=False)
            self.assertTrue((pkg / 'Plugins~/meta/PS5/libxlua.a.meta.tpl').is_file())
            self.assertTrue((pkg / 'Plugins~/meta/PS5.meta.tpl').is_file())

            # E1 overlay updates both Plugins~/aot and active Runtime/Plugins + .meta + tarball modes.
            funplus_upm.overlay(pkg, 'E1', 'ios-arm64', ios_bin, check_binaries=False)
            funplus_upm.overlay(pkg, 'E1', 'macos-universal', mac_bundle, check_binaries=False)
            funplus_upm.overlay(pkg, 'E1', 'ps5', ps5_bin, check_binaries=False)

            self.assertTrue((pkg / 'Runtime/Plugins/iOS/libxlua.a.meta').is_file())
            self.assertTrue((pkg / 'Runtime/Plugins/macOS/xlua.bundle.meta').is_file())
            self.assertTrue((pkg / 'Runtime/Plugins/PS5/libxlua.a.meta').is_file())
            self.assertFalse(list((pkg / 'Plugins~').rglob('*.meta')))
            tarball = root / 'check.tgz'
            upm.archive(pkg, tarball)
            # Tarball members must be strictly POSIX-sorted for cross-OS determinism.
            with tarfile.open(tarball, 'r:gz') as tf:
                names = [m.name for m in tf.getmembers()]
            self.assertEqual(names, sorted(names))
            funplus_upm.verify(pkg, tarball=tarball, check_binaries=False)

    def test_csharp_preprocessor_balance_and_upm_visibility(self):
        """Structural offline compiler guard: every C# source must have balanced #if/#endif
        (prevents CS1027) and no UPM generated template may touch internal ObjectTranslator APIs."""
        roots = [ROOT / 'native', ROOT / 'runtime', ROOT / 'upm/Editor']
        if PKG_DIR.is_dir():
            roots.append(PKG_DIR)
        checked = 0
        for base in roots:
            for cs in sorted(base.rglob('*.cs')):
                checked += 1
                depth = 0
                in_block = False
                for lineno, line in enumerate(cs.read_text('utf-8-sig', errors='replace').splitlines(), 1):
                    s = line.strip()
                    if in_block:
                        if '*/' in s:
                            in_block = False
                        continue
                    if s.startswith('/*'):
                        if '*/' not in s[2:]:
                            in_block = True
                        continue
                    if s.startswith('//'):
                        continue
                    m = re.match(r'^#\s*(if|elif|else|endif)\b', s)
                    if not m:
                        continue
                    kw = m.group(1)
                    if kw == 'if':
                        depth += 1
                    elif kw == 'endif':
                        depth -= 1
                        self.assertGreaterEqual(depth, 0, f'unmatched #endif in {cs}:{lineno}')
                    else:
                        self.assertGreater(depth, 0, f'unmatched #{kw} in {cs}:{lineno}')
                self.assertEqual(depth, 0, f'unclosed #if (depth={depth}) in {cs}')
        self.assertGreater(checked, 20)

        if PKG_DIR.is_dir():
            for tpl in sorted((PKG_DIR / 'Editor/Template').glob('*.tpl.txt')):
                text = tpl.read_text('utf-8-sig', errors='replace')
                self.assertNotIn('_translator.AllowFastVm', text, f'cross-asmdef internal access in {tpl.name}')

    def test_live_unity_three_engine_switch_and_hardening_verification(self):
        proof = json.loads(PROOF.read_text('utf8'))
        val = json.loads((DIST_DIR / 'validation.json').read_text('utf8'))
        self.assertEqual(proof.get('verificationMode', 'full_three_engine'), 'full_three_engine')
        self.assertEqual(set(proof['engines'].keys()), {'D+', 'E1', 'E2'})
        self.assertEqual(proof['package']['name'], 'com.funplus.xzlua')
        self.assertEqual(proof['package']['version'], funplus_upm.VERSION)
        self.assertEqual(proof['package']['content'], val['content'])
        self.assertEqual(proof['uiCheck']['detected'], 'E1')
        self.assertEqual(proof['uiCheck']['engines'], 'D+,E1,E2')
        self.assertEqual(proof['uiCheck']['scanUnlocked'], 'True')
        self.assertTrue(proof['wxGuardVerified'])
        self.assertTrue(proof['buildGuardAutoSyncBeforePlayerBindings'])
        self.assertTrue(proof['restoredToDefault'])

        # Lazy kill-switch proof: EnableNativeFastPath=false disables ABI probe AND VM fast paths!
        ks = proof['killSwitchProof']
        self.assertFalse(ks['nativeFastPathActive'])
        self.assertEqual(ks['abiMask'], 0)
        self.assertEqual((ks['sum'], ks['hp'], ks['vsum'], ks['tbl']), (5050, 107, 9, 41))

        # Verify all 3 engines actually executed inside IL2CPP Player with exact expected capabilities.
        e1 = proof['engines']['E1']
        dp = proof['engines']['D+']
        e2 = proof['engines']['E2']

        self.assertEqual(e1['pluginSha256'], val['engines']['E1']['plugins']['x86_64/xlua.dll'])
        self.assertTrue(e1['inlineVectors'])
        self.assertEqual(e1['jitEnabled'], 0)

        self.assertEqual(dp['pluginSha256'], val['engines']['D+']['plugins']['x86_64/xlua.dll'])
        self.assertFalse(dp['inlineVectors'])
        self.assertEqual(dp['jitEnabled'], 0)

        self.assertEqual(e2['pluginSha256'], val['engines']['E2']['plugins']['x86_64/xlua.dll'])
        self.assertTrue(e2['inlineVectors'])
        self.assertEqual(e2['jitEnabled'], 1)
        self.assertGreater(e2['jitEntries'], 0)

        for row in (e1, dp, e2):
            self.assertTrue(row['nativeFastPathActive'])
            self.assertEqual(row['abiMask'], 0x7FF)
            self.assertEqual((row['sum'], row['hp'], row['vec']), (500500, 123, 15))
            self.assertEqual(row['mixed12Check'], 85)
            self.assertEqual(row['cctorMarker'], 777)
            self.assertEqual(row['privateAccessibleSecret'], 42)
            self.assertEqual(row['installCsTableCheck'], 107)
            self.assertTrue(row['slotRetirementSafe'])
            self.assertTrue(row['csTypeLookupOk'])
            self.assertEqual(row['structCloneSum'], 15)
            self.assertEqual(row['rayTableCheck'], 6)
            self.assertEqual(row['lazyMethodAcc'], 266)
            self.assertEqual(row['customSetterVal'], 33)
            self.assertTrue(row['exceptionFormatOk'])
            self.assertEqual(row['vecIndexerSum'], 24)
            self.assertEqual(row['overloadPick'], 227)
            self.assertEqual(row['bridgePairCheck'], 34)
            self.assertEqual(row['bridgeNotifyCheck'], 17)

    def test_live_unity_high_stripping_lua_link_scanner_ab(self):
        proof = json.loads(PROOF.read_text('utf8'))
        ls = proof['linkScannerHighStrip']
        self.assertTrue(ls['controlStripped'])
        self.assertTrue(ls['autoPreserveSucceeded'])
        self.assertTrue(ls['ignoreIfMissingPresent'])
        self.assertEqual(ls['unresolvedCount'], 0)
        self.assertEqual(ls['ghostFalsePositives'], 0)
        self.assertEqual(
            ls['playerOutput'],
            'XZLINK_PLAYER|status=ok|a=45|b=22|c=99|d=7|e=8|mv=12|tc=14|dict=True|arr=True',
        )
        for expected in (
            'UnexportedGame.DirectUtil',
            'UnexportedGame.OuterBox/NestedCalc',
            'UnexportedGame.BracketTool',
            'UnexportedGame.AliasRootTool',
            'UnexportedGame.GlobalRootTool',
            'UnexportedGame.GenericArgItem',
            'UnexportedGame.MultiVarTool',
            'UnexportedGame.TableClosureTool',
            'UnexportedGame.DictValueItem',
            'UnexportedGame.ArrayElemTool',
        ):
            self.assertIn(expected, ls['additionalPreserved'])


if __name__ == '__main__':
    unittest.main()
