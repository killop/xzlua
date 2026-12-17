"""Verify the unified single-package FunPlus UPM release (dist/0.2.14/com.funplus.xzlua)."""
import json
from pathlib import Path
import shutil
import unittest

from freeze import ROOT, sha
import funplus_upm
import sources
import upm
from workdirs import scratch

DIST_DIR = ROOT / 'dist' / funplus_upm.VERSION
PKG_DIR = DIST_DIR / funplus_upm.NAME
PROOF = ROOT / 'reports/package/switch_verification.json'


class FunPlusUnifiedPackageTests(unittest.TestCase):
    def test_unified_package_structure_and_three_engines_only(self):
        self.assertTrue(PKG_DIR.is_dir(), 'missing dist/0.2.14/com.funplus.xzlua')
        cfg = funplus_upm.verify(PKG_DIR)
        self.assertEqual(cfg['name'], 'com.funplus.xzlua')
        self.assertEqual(cfg['version'], funplus_upm.VERSION)
        xz = cfg['xzlua']
        self.assertEqual(xz['defaultEngine'], 'E1')
        self.assertEqual(list(xz['engines'].keys()), ['D+', 'E1', 'E2'])
        self.assertNotIn('D', xz['engines'])
        self.assertFalse((PKG_DIR / 'Plugins~/standard').exists())

        val = json.loads((DIST_DIR / 'validation.json').read_text('utf8'))
        self.assertEqual(val['name'], 'com.funplus.xzlua')
        self.assertEqual(val['version'], funplus_upm.VERSION)
        self.assertEqual(val['native']['inputs'], sources.fingerprint())
        self.assertEqual(val['content'], upm.digest(upm.manifest(PKG_DIR)))

    def test_prebuilt_five_platform_binary_headers_and_coverage(self):
        # Verify real prebuilt binaries across Win64, Android ARM64/x86_64, iOS ARM64, macOS Universal2, and Linux x86_64.
        for eng_id, tag in funplus_upm.ENGINES:
            base = PKG_DIR / 'Plugins~' / tag
            self.assertEqual((base / 'x86_64/xlua.dll').read_bytes()[:2], b'MZ')
            self.assertEqual((base / 'Android/libs/arm64-v8a/libxlua.so').read_bytes()[:4], b'\x7fELF')
            self.assertEqual((base / 'Android/libs/x86_64/libxlua.so').read_bytes()[:4], b'\x7fELF')
            self.assertEqual((base / 'Linux/x86_64/libxlua.so').read_bytes()[:4], b'\x7fELF')
            # macOS Universal2 fat Mach-O magic (0xCAFEBABE big-endian)
            mac_bin = base / 'macOS/xlua.bundle/Contents/MacOS/xlua'
            self.assertEqual(mac_bin.read_bytes()[:4], b'\xca\xfe\xba\xbe')
            if eng_id in ('D+', 'E1'):
                self.assertEqual((base / 'iOS/libxlua.a').read_bytes()[:8], b'!<arch>\n')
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

    def test_editor_ui_switcher_and_build_guard_sources(self):
        ui_dir = PKG_DIR / 'Editor/XZLua'
        settings_cs = (ui_dir / 'XZLuaSettings.cs').read_text('utf8')
        switcher_cs = (ui_dir / 'XZLuaEngineSwitcher.cs').read_text('utf8')
        provider_cs = (ui_dir / 'XZLuaSettingsProvider.cs').read_text('utf8')
        scanner_cs = (ui_dir / 'XZLuaLinkScanner.cs').read_text('utf8')

        self.assertIn('ProjectSettings/XZLuaSettings.json', settings_cs)
        self.assertIn('public string engine = "E1";', settings_cs)
        self.assertIn('enum XZLuaLinkScanMode', settings_cs)
        self.assertIn('com.funplus.xzlua', switcher_cs)
        self.assertIn('IPreprocessBuildWithReport', switcher_cs)
        self.assertIn('ValidateBuildTarget', switcher_cs)
        self.assertIn('Client.Embed', switcher_cs)
        self.assertIn('SwitchEngineFromCommandLine', switcher_cs)
        self.assertIn('[SettingsProvider]', provider_cs)
        self.assertIn('Project/XZLua', provider_cs)
        self.assertIn('XLua/XZLua Settings...', provider_cs)
        self.assertIn('Copy SHA', provider_cs)
        self.assertIn('DrawLinkScannerSection', provider_cs)
        self.assertIn('IUnityLinkerProcessor', scanner_cs)
        self.assertIn('GenerateAdditionalLinkXmlFile', scanner_cs)
        self.assertIn('ExtractChainsFromLua', scanner_cs)
        self.assertIn('ScanFromCommandLine', scanner_cs)

    def test_overlay_supports_ios_macos_ps5_and_blocks_e2_wx(self):
        with scratch() as tmp:
            root = Path(tmp)
            pkg = root / funplus_upm.NAME
            shutil.copytree(PKG_DIR, pkg)

            ios_bin = root / 'libxlua-ios.a'
            ios_bin.write_bytes(b'!<arch>\nfake-ios')
            ps5_bin = root / 'libxlua-ps5.a'
            ps5_bin.write_bytes(b'!<arch>\nfake-ps5')
            mac_bundle = root / 'xlua.bundle'
            (mac_bundle / 'Contents/MacOS').mkdir(parents=True)
            (mac_bundle / 'Contents/MacOS/xlua').write_bytes(b'fake-macho')

            # E2 on W^X platforms must be rejected deterministically.
            for target, path in [('ios-arm64', ios_bin), ('ps5', ps5_bin)]:
                with self.assertRaisesRegex(ValueError, 'W\\^X'):
                    funplus_upm.overlay(pkg, 'E2', target, path)

            # E1 overlay updates both Plugins~/aot and active Runtime/Plugins + .meta.
            funplus_upm.overlay(pkg, 'E1', 'ios-arm64', ios_bin)
            funplus_upm.overlay(pkg, 'E1', 'macos-universal', mac_bundle)
            funplus_upm.overlay(pkg, 'E1', 'ps5', ps5_bin)

            self.assertTrue((pkg / 'Runtime/Plugins/iOS/libxlua.a.meta').is_file())
            self.assertTrue((pkg / 'Runtime/Plugins/macOS/xlua.bundle.meta').is_file())
            self.assertTrue((pkg / 'Runtime/Plugins/PS5/libxlua.a.meta').is_file())
            self.assertFalse(list((pkg / 'Plugins~').rglob('*.meta')))
            funplus_upm.verify(pkg)

    def test_live_unity_three_engine_switch_verification(self):
        proof = json.loads(PROOF.read_text('utf8'))
        val = json.loads((DIST_DIR / 'validation.json').read_text('utf8'))
        self.assertEqual(proof['package']['name'], 'com.funplus.xzlua')
        self.assertEqual(proof['package']['version'], funplus_upm.VERSION)
        self.assertEqual(proof['package']['content'], val['content'])
        self.assertEqual(proof['uiCheck']['detected'], 'E1')
        self.assertEqual(proof['uiCheck']['engines'], 'D+,E1,E2')
        self.assertTrue(proof['wxGuardVerified'])
        self.assertTrue(proof['restoredToDefault'])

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

    def test_live_unity_high_stripping_lua_link_scanner_ab(self):
        proof = json.loads(PROOF.read_text('utf8'))
        ls = proof['linkScannerHighStrip']
        self.assertTrue(ls['controlStripped'])
        self.assertTrue(ls['autoPreserveSucceeded'])
        self.assertEqual(ls['ghostFalsePositives'], 0)
        self.assertEqual(ls['playerOutput'], 'XZLINK_PLAYER|status=ok|a=45|b=22|c=99')
        for expected in (
            'UnexportedGame.DirectUtil',
            'UnexportedGame.OuterBox/NestedCalc',
            'UnexportedGame.BracketTool',
        ):
            self.assertIn(expected, ls['additionalPreserved'])


if __name__ == '__main__':
    unittest.main()
