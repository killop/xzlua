"""Verify 0.2.12 five-platform compatibility (Win64, macOS, Android, iOS, PS5), TRC/ABI guards and UPM multi-plugin."""
from pathlib import Path
import shutil
import unittest

import acceptance
import native
import parity
import registration
import sources
import upm
import upstream
from freeze import ROOT, sha
from workdirs import scratch

HERE = ROOT/'reports/platforms'
PREVIOUS = ROOT/'reports/portable'
DIST = ROOT/'dist/0.2.12/upm'
DIST_ASSETS = ROOT/'dist/0.2.12/assets'
DIST_ROOT = ROOT/'dist/0.2.12'


def data(name, folder=HERE):
    return acceptance.read(folder/(name+'.json'))


class CrossPlatformReleaseTests(unittest.TestCase):
    def test_release_and_multi_plugin_distribution(self):
        builds = data('builds')
        self.assertEqual(acceptance.current_build()['native']['inputs'], acceptance.ledger_native_inputs())
        self.assertEqual(sha((HERE/'builds.json').read_bytes()),
                         acceptance.read(ROOT/'reports/aligned/builds.json')['previousBuilds'])
        self.assertEqual(builds['previousBuilds'], sha((PREVIOUS/'builds.json').read_bytes()))
        self.assertEqual(builds['protocol'], upm.PROTOCOL)
        stamp = acceptance.source_stamps('platforms/builds.json')
        if DIST.is_dir():
            val = acceptance.read(DIST/'validation.json')
            val_assets = acceptance.read(DIST_ASSETS/'validation.json')
            self.assertEqual(val['native'], builds['native'])
            self.assertEqual(val_assets['native'], builds['native'])
            for g, engine in parity.CANDIDATES.items():
                record = builds['profiles'][g]
                self.assertTrue(record['version'].startswith('0.2.12-'))
                if engine:
                    self.assertEqual(record['plugin'], builds['native']['dlls'][engine])
                    self.assertEqual(set(record['extraPlugins']), {'android-arm64', 'android-x86_64'})
                else:
                    self.assertEqual(record['plugin'], data('builds', PREVIOUS)['profiles'][g]['plugin'])
                for path, digest in record['changes'].items():
                    self.assertEqual(stamp[g][path], digest)
                upm.verify(DIST, val['profiles'][g])
                self.assertEqual(record['assets'], val_assets['profiles'][g]['sha256'])
                self.assertEqual(
                    sha((DIST_ASSETS/val_assets['profiles'][g]['archive']).read_bytes()),
                    record['assets'],
                )
                acceptance.same_build(record, data('parity')['profiles'][g])
                if engine:
                    pkg = DIST/engine/upm.NAME
                    arm64_meta = (pkg/(upm.EXTRA_PLUGINS['android-arm64']+'.meta')).read_text('utf8')
                    x64_meta = (pkg/(upm.EXTRA_PLUGINS['android-x86_64']+'.meta')).read_text('utf8')
                    self.assertIn('CPU: ARM64', arm64_meta)
                    self.assertIn('CPU: x86_64', x64_meta)
                    self.assertIn('Android: Android', arm64_meta)
            self.assertEqual(
                upm.manifest(DIST_ROOT/upm.NAME),
                upm.manifest(DIST/'bridge'/upm.NAME),
            )

    def test_upstream_projection(self):
        proof = data('upstream')
        self.assertEqual(proof['status'], 'reconstructed')
        self.assertEqual(proof['candidate'], upstream.ZLUA)
        self.assertEqual(proof['lockDigest'], sha(upstream.ZLOCK.read_bytes()))
        self.assertEqual(set(proof['bindingInputs']), set(upstream.ZBINDINGS))
        stamps = acceptance.source_stamps('platforms/builds.json')
        for key, entry in proof['bindingInputs'].items():
            self.assertEqual(entry['old'], entry['candidate'])
            for g in parity.CANDIDATES:
                self.assertEqual(stamps[g]['XLua/Src/XZLua/'+key], entry['candidate'])

    def test_five_platform_source_guards_and_jit_blocks(self):
        platform_h = (ROOT/'native/platform.h').read_text('utf8')
        restricted_h = (ROOT/'native/platform_lua_restricted.h').read_text('utf8')
        scalar_cs = (ROOT/'native/ScalarHost.cs').read_text('utf8')
        catalog_cs = (ROOT/'runtime/MethodCatalog.cs').read_text('utf8')
        siggen_cs = (ROOT/'runtime/Editor/SignatureGenerator.cs').read_text('utf8')
        native_py = (ROOT/'tools/native.py').read_text('utf8')

        # Native PS5 + macOS + W^X guards
        self.assertIn('__PROSPERO__', platform_h)
        self.assertIn('sceKernelDlsym', platform_h)
        self.assertIn('XZLUA_STATIC_IL2CPP', platform_h)
        self.assertIn('xzlua_set_symbol_resolver', platform_h)
        self.assertIn('GameAssembly.dylib', platform_h)
        self.assertIn('xzlua_disabled_tmpfile', restricted_h)
        self.assertIn('lua_tmpnam', restricted_h)
        self.assertIn('l_popen', restricted_h)

        # C# five-platform guards, 32-bit IntPtr.Size==8 gate, PS5 static/PRX library names
        for src in (scalar_cs, catalog_cs, siggen_cs):
            self.assertIn('UNITY_STANDALONE_OSX', src)
            self.assertIn('UNITY_PS5', src)
        self.assertIn('IntPtr.Size != 8', scalar_cs)
        self.assertIn('IntPtr.Size != 8', catalog_cs)
        self.assertIn('UNITY_PS5 && !XZLUA_PS5_PRX', scalar_cs)
        self.assertIn('UNITY_PS5 && !XZLUA_PS5_PRX', catalog_cs)

        # iOS build must not define LUA_USE_POSIX
        ios_fn = native_py.split('def _compile_ios_arm64', 1)[1].split('def _compile_macos_universal', 1)[0]
        self.assertNotIn('-DLUA_USE_POSIX', ios_fn)
        self.assertIn('-DLUA_USE_IOS', ios_fn)
        self.assertIn('restricted=True', ios_fn)

        # Both iOS and PS5 must reject JIT builds deterministically.
        with scratch() as tmp:
            for target in ('ios-arm64', 'ps5'):
                with self.subTest(target=target):
                    with self.assertRaises(ValueError):
                        native.compile_vm(Path(tmp)/target, jit=True, target=target)

    def test_cross_abi_sysv_trc_and_ps5_static_proofs(self):
        cross = data('cross_abi')
        self.assertTrue(cross['iosJitGuardRejected'])
        self.assertTrue(cross['ps5JitGuardRejected'])
        self.assertIn('xzlua_set_symbol_resolver', cross['requiredExports'])

        if DIST_ROOT.is_dir():
            self.assertEqual(cross, acceptance.read(DIST_ROOT/'cross_abi.json'))
            for eng in ('bridge', 'aot', 'jit'):
                arm = cross['engines'][eng]
                so = DIST_ROOT/arm['path']
                self.assertTrue(so.is_file())
                self.assertEqual(sha(so.read_bytes()), arm['sha256'])
                self.assertTrue(arm['aapcs64HfaVerified'])
                self.assertTrue(arm['aapcs64Pod12Verified'])

                x64 = cross['sysvAmd64'][eng]
                so_x64 = DIST_ROOT/x64['path']
                self.assertTrue(so_x64.is_file())
                self.assertEqual(sha(so_x64.read_bytes()), x64['sha256'])
                self.assertTrue(x64['sysvSseVecVerified'])
                self.assertTrue(x64['sysvIntPod12Verified'])

        ps5 = cross['ps5StaticCheck']
        self.assertTrue(ps5['ps5WxCompileErrorVerified'])
        self.assertTrue(ps5['ps5NoDlfcnVerified'])
        self.assertTrue(ps5['ps5NoHardMonoGcRootVerified'])
        self.assertGreaterEqual(ps5['ps5StaticIl2cppSymbols'], 55)

        for key in ('arm64-bridge', 'arm64-aot', 'x86_64-bridge', 'x86_64-aot'):
            row = cross['restrictedNoSocket'][key]
            self.assertTrue(row['restricted'])
            self.assertFalse(row['luasocket'])

    def test_upm_overlay_for_ios_macos_and_private_ps5(self):
        with scratch() as tmp:
            root = Path(tmp)
            pkg = root/upm.NAME
            if (DIST/'aot'/upm.NAME).is_dir():
                shutil.copytree(DIST/'aot'/upm.NAME, pkg)
            else:
                # Works cleanly in a fresh git clone where gitignored historical dist/0.2.12 is absent.
                import funplus_upm
                base_pkg = ROOT/'dist'/funplus_upm.VERSION/funplus_upm.NAME
                self.assertTrue(base_pkg.is_dir(), f'missing published UPM package: {base_pkg}')
                shutil.copytree(base_pkg, pkg)

            # Simulate overlaying iOS static lib, macOS Universal2 bundle, and private PS5 lib.
            ios_bin = root/'libxlua-ios.a'
            ios_bin.write_bytes(b'!<arch>\nfake-ios')
            ps5_bin = root/'libxlua-ps5.a'
            ps5_bin.write_bytes(b'!<arch>\nfake-ps5')
            mac_bundle = root/'xlua.bundle'
            (mac_bundle/'Contents/MacOS').mkdir(parents=True)
            (mac_bundle/'Contents/MacOS/xlua').write_bytes(b'fake-macho')
            (mac_bundle/'Contents/Info.plist').write_text('<plist/>', encoding='utf8')

            upm.overlay_plugin(pkg, 'ios-arm64', ios_bin)
            upm.overlay_plugin(pkg, 'macos-universal', mac_bundle)
            upm.overlay_plugin(pkg, 'ps5', ps5_bin)

            self.assertIn('iPhone: iOS', (pkg/(upm.EXTRA_PLUGINS['ios-arm64']+'.meta')).read_text('utf8'))
            self.assertIn('OSXUniversal', (pkg/(upm.EXTRA_PLUGINS['macos-universal']+'.meta')).read_text('utf8'))
            self.assertIn('PS5: PS5', (pkg/(upm.EXTRA_PLUGINS['ps5']+'.meta')).read_text('utf8'))
            # Files inside .bundle must not generate nested .meta files.
            self.assertFalse((pkg/'Runtime/Plugins/macOS/xlua.bundle/Contents/Info.plist.meta').exists())

    def test_contract_parity_registration_and_docs(self):
        contract = data('parity')
        previous = data('parity', PREVIOUS)
        self.assertEqual(contract['differences'], [])
        self.assertEqual((contract['cases'], contract['hosts']), (809, 8))
        self.assertEqual(contract['fixtures'], previous['fixtures'])
        for g in parity.CANDIDATES:
            for host in parity.HOSTS:
                a, b = (doc['profiles'][g][host] for doc in (contract, previous))
                self.assertEqual(a['observations'], b['observations'])
                self.assertEqual(a['storageEnvironments'], 2)
        names = data('registration')
        acceptance.same_build(data('builds')['profiles']['D+'], names['D+'])
        for g in ('A', 'D+'):
            self.assertEqual(names[g]['probe'], sha(registration.PROBE.read_bytes()))
            for host in parity.HOSTS:
                self.assertEqual(names[g][host], 'registration-ok|12|20')
        doc = (ROOT/'docs/cross-platform.md').read_text('utf8')
        for token in ('PS5', 'macOS', 'iOS', 'Android', 'XLUA_NO_LUASOCKET', 'com.apple.security.cs.allow-jit', 'IntPtr.Size == 8', 'ULP'):
            self.assertIn(token, doc)


if __name__ == '__main__':
    unittest.main()
