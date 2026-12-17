"""Verify the unified single-package FunPlus UPM release (dist/0.2.15/com.funplus.xzlua)
and all 0.2.15 architectural hardening gates (16 KB Android, GLIBC <= 2.28, +x, LF-only,
BuildPlayerProcessor, scoped Lua link scanner, lazy kill-switch, .cctor, mixed 12B ABI).
"""
import json
from pathlib import Path
import shutil
import unittest

import binary_gates
from freeze import ROOT, sha
import funplus_upm
import native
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
        self.assertEqual(xz['nativeInputs'], sources.fingerprint())
        self.assertEqual(list(xz['engines'].keys()), ['D+', 'E1', 'E2'])
        self.assertNotIn('D', xz['engines'])
        self.assertFalse((PKG_DIR / 'Plugins~/standard').exists())

        for eng_id in ('D+', 'E1', 'E2'):
            self.assertIn('Linux', xz['engines'][eng_id]['platforms'])

        val = json.loads((DIST_DIR / 'validation.json').read_text('utf8'))
        self.assertEqual(val['name'], 'com.funplus.xzlua')
        self.assertEqual(val['version'], funplus_upm.VERSION)
        self.assertEqual(val['native']['inputs'], sources.fingerprint())
        self.assertEqual(val['content'], upm.digest(upm.manifest(PKG_DIR)))

    def test_prebuilt_five_platform_binary_compliance_gates(self):
        # Verify real prebuilt binaries across Win64, Android ARM64/x86_64 (16 KB!),
        # iOS ARM64, macOS Universal2 (arm64 + x86_64 + CFBundleVersion), and Linux x86_64 (GLIBC <= 2.28!).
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
        self.assertIn('xzlua_il2cpp_class_init', host_cpp)
        self.assertIn('xzlua_il2cpp_object_new', host_cpp)
        self.assertIn('struct WatchedTableGuard', layout_cpp)
        self.assertIn('rawsetWatched(L,1);', layout_cpp)
        self.assertIn('static void writeSlot', store_inl)
        self.assertIn('findFreeBit', store_inl)
        self.assertIn('!api.registerRoot(', store_inl)
        self.assertIn('findPublicDeclaredMethod', types_inl)
        self.assertIn('if (!luaL_newmetatable(', types_inl)
        self.assertNotIn('p->objectStore.writeBox(typeObj);', types_inl)
        self.assertIn('!UNITY_2023_1_OR_NEWER', scalar_cs)
        self.assertIn('UNITY_STANDALONE_LINUX', scalar_cs)
        self.assertIn('TryGCHandleToUInt32', scalar_cs)
        self.assertIn('EnsureNativeAbiVerified', scalar_cs)
        self.assertNotIn('static readonly bool nativeAbiVerified', scalar_cs)
        self.assertIn('if (!allFloat && !allInt) return IntPtr.Zero;', layout_cs)
        self.assertIn('TryNativeTypeById(state, typeId)', layout_cs)
        self.assertIn('translator.NativeBindingActive', catalog_cs)

        # ZLuaVM staging fixes (lgc.cpp marking & OP_GETTABLE needAnchor) without touching frozen files
        frozen_gc = (ROOT / 'native/zluavm/lgc.cpp').read_bytes()
        patched_gc = native.zluavm_gc(frozen_gc.decode('utf8'))
        self.assertIn('ZLUA_WATCH_XLUA | ZLUA_WATCH_SOURCE', patched_gc)
        self.assertEqual((ROOT / 'native/zluavm/lgc.cpp').read_bytes(), frozen_gc)
        patched_vm = native.zluavm_dispatch((ROOT / 'native/zluavm/lvm.cpp').read_text('utf8'))
        self.assertIn('const int needAnchor = icCandidate && (GETARG_A(i) == GETARG_B(i));', patched_vm)

        # Root Cause 3 & 4: UPM Editor Switcher & Lua Link Scanner invariants
        ui_dir = PKG_DIR / 'Editor/XZLua'
        settings_cs = (ui_dir / 'XZLuaSettings.cs').read_text('utf8')
        switcher_cs = (ui_dir / 'XZLuaEngineSwitcher.cs').read_text('utf8')
        provider_cs = (ui_dir / 'XZLuaSettingsProvider.cs').read_text('utf8')
        scanner_cs = (ui_dir / 'XZLuaLinkScanner.cs').read_text('utf8')

        self.assertIn('ProjectSettings/XZLuaSettings.json', settings_cs)
        self.assertIn('public string nativeInputs;', settings_cs)
        self.assertIn('class XZLuaEngineBuildGuard : BuildPlayerProcessor', switcher_cs)
        self.assertNotIn('IPreprocessBuildWithReport', switcher_cs)
        self.assertIn('CopyEntryAtomic', switcher_cs)
        self.assertIn('IsHostNativePluginLoadedInProcess', switcher_cs)
        self.assertIn('PermissionError', switcher_cs)
        self.assertIn('ResolveSafeSubPath', switcher_cs)
        self.assertIn('DelayedTextField', provider_cs)
        self.assertIn('RefreshStatus'.replace('Status', ' Status'), provider_cs)
        self.assertIn('ignoreIfMissing=\\"1\\"', scanner_cs)
        self.assertIn('AppendBracketSegments', scanner_cs)
        self.assertIn('ResolveScopedAlias', scanner_cs)
        self.assertNotIn('Generator.GetGenConfig', scanner_cs)
        self.assertIn('t.IsVisible', scanner_cs)
        self.assertIn('IUnityLinkerProcessor', scanner_cs)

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

            # E2 on W^X platforms must be rejected deterministically.
            for target, path in [('ios-arm64', ios_bin), ('ps5', ps5_bin)]:
                with self.assertRaisesRegex(ValueError, 'W\\^X'):
                    funplus_upm.overlay(pkg, 'E2', target, path)

            # Overlaying a NON-default engine (D+ ps5) MUST still populate Plugins~/meta/PS5/libxlua.a.meta.tpl!
            funplus_upm.overlay(pkg, 'D+', 'ps5', ps5_bin)
            self.assertTrue((pkg / 'Plugins~/meta/PS5/libxlua.a.meta.tpl').is_file())
            self.assertTrue((pkg / 'Plugins~/meta/PS5.meta.tpl').is_file())

            # E1 overlay updates both Plugins~/aot and active Runtime/Plugins + .meta + tarball modes.
            funplus_upm.overlay(pkg, 'E1', 'ios-arm64', ios_bin)
            funplus_upm.overlay(pkg, 'E1', 'macos-universal', mac_bundle)
            funplus_upm.overlay(pkg, 'E1', 'ps5', ps5_bin)

            self.assertTrue((pkg / 'Runtime/Plugins/iOS/libxlua.a.meta').is_file())
            self.assertTrue((pkg / 'Runtime/Plugins/macOS/xlua.bundle.meta').is_file())
            self.assertTrue((pkg / 'Runtime/Plugins/PS5/libxlua.a.meta').is_file())
            self.assertFalse(list((pkg / 'Plugins~').rglob('*.meta')))
            tarball = root / 'check.tgz'
            upm.archive(pkg, tarball)
            funplus_upm.verify(pkg, tarball=tarball, check_binaries=False)

    def test_live_unity_three_engine_switch_and_hardening_verification(self):
        proof = json.loads(PROOF.read_text('utf8'))
        val = json.loads((DIST_DIR / 'validation.json').read_text('utf8'))
        self.assertEqual(proof['package']['name'], 'com.funplus.xzlua')
        self.assertEqual(proof['package']['version'], funplus_upm.VERSION)
        self.assertEqual(proof['package']['content'], val['content'])
        self.assertEqual(proof['uiCheck']['detected'], 'E1')
        self.assertEqual(proof['uiCheck']['engines'], 'D+,E1,E2')
        self.assertEqual(proof['uiCheck']['scanUnlocked'], 'True')
        self.assertTrue(proof['wxGuardVerified'])
        self.assertTrue(proof['buildGuardAutoSyncBeforePlayerBindings'])
        self.assertTrue(proof['restoredToDefault'])

        # Lazy kill-switch proof: EnableNativeFastPath=false never runs ProbeNativeAbi()!
        ks = proof['killSwitchProof']
        self.assertFalse(ks['nativeFastPathActive'])
        self.assertEqual(ks['abiMask'], 0)
        self.assertEqual((ks['sum'], ks['hp']), (5050, 107))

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
            self.assertEqual(row['abiMask'], 0x1FF)
            self.assertEqual((row['sum'], row['hp'], row['vec']), (500500, 123, 15))
            self.assertEqual(row['mixed12Check'], 85)
            self.assertEqual(row['cctorMarker'], 777)

    def test_live_unity_high_stripping_lua_link_scanner_ab(self):
        proof = json.loads(PROOF.read_text('utf8'))
        ls = proof['linkScannerHighStrip']
        self.assertTrue(ls['controlStripped'])
        self.assertTrue(ls['autoPreserveSucceeded'])
        self.assertTrue(ls['ignoreIfMissingPresent'])
        self.assertEqual(ls['unresolvedCount'], 0)
        self.assertEqual(ls['ghostFalsePositives'], 0)
        self.assertEqual(ls['playerOutput'], 'XZLINK_PLAYER|status=ok|a=45|b=22|c=99|d=7|e=8')
        for expected in (
            'UnexportedGame.DirectUtil',
            'UnexportedGame.OuterBox/NestedCalc',
            'UnexportedGame.BracketTool',
            'UnexportedGame.AliasRootTool',
            'UnexportedGame.GlobalRootTool',
            'UnexportedGame.GenericArgItem',
        ):
            self.assertIn(expected, ls['additionalPreserved'])


if __name__ == '__main__':
    unittest.main()
