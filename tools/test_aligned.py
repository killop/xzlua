"""Verify 0.2.13 D+/E1/E2 alignment, runtime kill-switch, strict 0 B steady frametime, and full E1 1,000-type suite."""
import csv
import math
from pathlib import Path
from statistics import median
import unittest

import acceptance
import binding_bench
import frametime
import native
import parity
import registration
import retention
import scale_bench
import sources
import upm
import upstream
from freeze import ROOT, sha
from workdirs import scratch

HERE = ROOT/'reports/aligned'
PREVIOUS = ROOT/'reports/platforms'
DIST = ROOT/'dist/0.2.13/upm'
DIST_ASSETS = ROOT/'dist/0.2.13/assets'
DIST_ROOT = ROOT/'dist/0.2.13'


def data(name, folder=HERE):
    return acceptance.read(folder/(name+'.json'))


def retained(rows, phase):
    return median(r[phase]['managed'] - r['empty']['managed'] for r in rows)


class AlignedReleaseTests(unittest.TestCase):
    def test_release_and_distribution(self):
        builds = data('builds')
        self.assertEqual(acceptance.current_build()['native']['inputs'], acceptance.ledger_native_inputs())
        self.assertEqual(sha((HERE/'builds.json').read_bytes()),
                         acceptance.read(ROOT/'reports/hardened/builds.json')['previousBuilds'])
        self.assertEqual(builds['previousBuilds'], sha((PREVIOUS/'builds.json').read_bytes()))
        self.assertEqual(builds['protocol'], upm.PROTOCOL)
        stamp = acceptance.source_stamps('aligned/builds.json')
        if DIST.is_dir():
            val = acceptance.read(DIST/'validation.json')
            val_assets = acceptance.read(DIST_ASSETS/'validation.json')
            self.assertEqual(val['native'], builds['native'])
            self.assertEqual(val_assets['native'], builds['native'])
            for g, engine in parity.CANDIDATES.items():
                record = builds['profiles'][g]
                self.assertTrue(record['version'].startswith('0.2.13-'))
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
                acceptance.same_build(record, data('parity')['profiles'][g], data('scale60')['builds'][g])
            self.assertEqual(
                upm.manifest(DIST_ROOT/upm.NAME),
                upm.manifest(DIST/'bridge'/upm.NAME),
            )

    def test_zluavm_dispatch_staging_preserves_frozen_lvm(self):
        frozen = (ROOT/'native/zluavm/lvm.cpp').read_bytes()
        baseline = acceptance.read(ROOT/'baselines/native.json')
        self.assertEqual(sha(frozen), baseline['inputs']['zluavm']['files']['lvm.cpp']['local'])
        text = native.zluavm_dispatch(frozen.decode('utf8'))
        self.assertIn('p->sizeupvalues == 0', text)
        self.assertIn('luaC_objbarrier(L, p, ncl);', text)
        self.assertEqual(text.count('ic->kind != ZLUA_IC_EMPTY && ic->epoch != '), 4)
        self.assertIn('zlua_ic_try_get(L, ic, rb, rc, ra)', text)
        self.assertIn('zlua_ic_try_set(L, ic, ra, rb, rc)', text)
        self.assertEqual((ROOT/'native/zluavm/lvm.cpp').read_bytes(), frozen)

    def test_runtime_kill_switch_source_guards(self):
        binding_cs = (ROOT/'runtime/Binding.cs').read_text('utf8')
        scalar_cs = (ROOT/'native/ScalarHost.cs').read_text('utf8')
        catalog_cs = (ROOT/'runtime/MethodCatalog.cs').read_text('utf8')
        self.assertIn('class XZRuntimeOptions', binding_cs)
        self.assertIn('volatile bool enableNativeFastPath = true;', binding_cs)
        self.assertIn('EnableNativeFastPath', binding_cs)
        self.assertIn('NativeFastPathActive', binding_cs)
        self.assertIn('NativeBindingActive', binding_cs)
        self.assertIn('SnapshotFastFlags()', scalar_cs)
        self.assertIn('if (!XZRuntimeOptions.EnableNativeFastPath) return 0;', scalar_cs)
        self.assertIn('EnsureNativeAbiVerified()', scalar_cs)
        self.assertIn('translator.NativeBindingActive', catalog_cs)

    def test_cross_abi_trc_and_ps5_proofs(self):
        cross = data('cross_abi')
        self.assertTrue(cross['iosJitGuardRejected'])
        self.assertTrue(cross['ps5JitGuardRejected'])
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

    def test_contract_parity_registration_and_upstream(self):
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
        for g in ('D+', 'E1'):
            acceptance.same_build(data('builds')['profiles'][g], names[g])
        self.assertEqual(names['A']['plugin'], data('ops')['A']['build']['plugin'])
        for g in ('A', 'D+', 'E1'):
            self.assertEqual(names[g]['probe'], sha(registration.PROBE.read_bytes()))
            for host in parity.HOSTS:
                self.assertEqual(names[g][host], 'registration-ok|12|20')
        proof = data('upstream')
        self.assertEqual(proof['status'], 'reconstructed')
        self.assertEqual(proof['candidate'], upstream.ZLUA)
        self.assertEqual(proof['lockDigest'], sha(upstream.ZLOCK.read_bytes()))
        self.assertEqual(set(proof['bindingInputs']), set(upstream.ZBINDINGS))
        stamps = acceptance.source_stamps('aligned/builds.json')
        for key, entry in proof['bindingInputs'].items():
            self.assertEqual(entry['old'], entry['candidate'])
            for g in parity.CANDIDATES:
                self.assertEqual(stamps[g]['XLua/Src/XZLua/'+key], entry['candidate'])

    def test_frametime_strict_zero_steady_alloc_across_all_three(self):
        ft = data('frametime')
        self.assertEqual(ft['probe'], sha(frametime.PROBE.read_bytes()))
        self.assertEqual((ft['frames'], ft['rounds']), (1200, 3))
        builds = data('builds')['profiles']
        for g in ('D+', 'E1', 'E2'):
            acceptance.same_build(builds[g], ft['profiles'][g]['build'])
        checksums = {ft['profiles'][g]['summary']['checksum'] for g in ('A', 'Z', 'D+', 'E1', 'E2')}
        waves = {ft['profiles'][g]['summary']['waves'] for g in ('A', 'Z', 'D+', 'E1', 'E2')}
        self.assertEqual(len(checksums), 1)
        self.assertEqual(waves, {1320})
        a = ft['profiles']['A']['summary']
        z = ft['profiles']['Z']['summary']
        d = ft['profiles']['D+']['summary']
        e1 = ft['profiles']['E1']['summary']
        e2 = ft['profiles']['E2']['summary']
        # All three native profiles achieve strict 0 B steady-frame allocation and 0 GC pauses.
        for row in (d, e1, e2):
            self.assertEqual(row['abiMask'], 0x1FF)
            self.assertEqual(row['gcCollections'], 0)
            self.assertEqual(row['gcMaxPauseMs'], 0.0)
            self.assertEqual(row['steadyAllocMaxBytes'], 0)
            self.assertEqual(row['steadyAllocTotalBytes'], 0)
        self.assertGreater(a['gcCollections'], 0)
        self.assertGreater(z['gcCollections'], 0)
        self.assertLess(d['p50Ms'], z['p50Ms'])
        for row in (e1, e2):
            self.assertLess(row['p50Ms'], z['p50Ms'])
            self.assertLess(row['p95Ms'], z['p95Ms'])
            self.assertLess(row['p99Ms'], z['p99Ms'])
            self.assertLess(row['p999Ms'], z['p999Ms'])
            self.assertLess(row['p99Ms'], a['p99Ms'])
            self.assertLess(row['p999Ms'], a['p999Ms'])
        self.assertLess(e1['p99Ms'], 0.05)
        self.assertLess(e2['p99Ms'], 0.04)
        with (HERE/'frametime.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r['profile'] for r in rows], ['A', 'Z', 'D+', 'E1', 'E2'])
        for r in rows:
            self.assertEqual(float(r['p99Ms']), ft['profiles'][r['profile']]['summary']['p99Ms'])

    def test_triple_sixty_zero_alloc_and_eleven_op_beats_zlua(self):
        doc, batches = data('scale60'), data('batches')
        self.assertEqual(doc['runs'], 3)
        self.assertEqual({k: sha(v.encode()) for k, v in scale_bench.fixture().items()},
                         data('collector', ROOT/'reports/shared')['fixture'])
        with (HERE/'Scale60.csv').open(encoding='utf-8-sig', newline='') as stream:
            speeds = list(csv.reader(stream))[1:]
        with (HERE/'GC60.csv').open(encoding='utf-8-sig', newline='') as stream:
            counts = list(csv.reader(stream))[1:]
        self.assertEqual((len(speeds), len(counts)), (120, 120))
        for host in parity.HOSTS:
            for i, g in enumerate(('A', *parity.CANDIDATES)):
                row = doc[host][g]
                raw = batches[host][g]
                self.assertEqual(len(raw), 3)
                self.assertEqual(row['gc'], [max(map(max, col)) for col in zip(*raw)])
                ratio = [a/b for a, b in zip(doc[host]['A']['ns'], row['ns'])]
                self.assertEqual(row['speed'], ratio)
                self.assertAlmostEqual(row['mean'], math.exp(sum(map(math.log, ratio))/60))
                self.assertEqual([r[3+i] for r in speeds if r[2] == host], [f'{v:.3f}×' for v in ratio])
                self.assertEqual([int(r[4+i]) for r in counts if r[2] == host], row['gc'])
        # D+, E1, E2 all hit 60/60 faster than xLua on Player AND 60/60 zero-alloc on BOTH hosts!
        for g in ('D+', 'E1', 'E2'):
            self.assertEqual(sum(v >= 1.0 for v in doc['player'][g]['speed']), 60)
            self.assertEqual(sum(v == 0 for v in doc['player'][g]['gc']), 60)
            self.assertEqual(sum(v == 0 for v in doc['editor'][g]['gc']), 60)
        # 11-op: D+, E1, and E2 ALL beat ZLua 1.2.0 11/11 on both Player and Editor!
        ops = data('ops')
        for g in ('D+', 'E1', 'E2'):
            acceptance.same_build(data('builds')['profiles'][g], ops[g]['build'])
        binding_bench.require_zlua(ops, ('D+', 'E1', 'E2'))
        comp_z = binding_bench.comparison(ops, 'Z')
        self.assertGreater(min(comp_z['player']['E1'].values()), 1.20)
        self.assertGreater(comp_z['player']['E1']['packed'], 1.30)
        for host, n in [('player', 10), ('editor', 5)]:
            for g in ('A', 'Z', 'D+', 'E1', 'E2'):
                self.assertEqual(len(ops[g][host]), n)

    def test_e1_and_dplus_thousand_type_memory_size_coldstart_and_ownership(self):
        builds = data('builds')['profiles']
        sizes, compared = data('sizes'), data('comparison')
        self.assertEqual(set(compared['builds']), {'A', 'Z', 'D+', 'E1'})
        z_priv = median(r['stages']['repeat']['private'] - r['stages']['empty']['private']
                        for r in compared['runs']['1000']['Z'])
        z_ws = median(r['peakWorking'] for r in compared['runs']['1000']['Z'])
        z_commit = median(r['peakCommit'] for r in compared['runs']['1000']['Z'])
        a_ws = median(r['peakWorking'] for r in compared['runs']['1000']['A'])

        self.assertEqual(sizes['0.2.11'], data('sizes', ROOT/'reports/portable')['D+'])
        self.assertEqual(sizes['E1']['gameAssembly'], sizes['D+']['gameAssembly'])
        self.assertEqual(sizes['E1']['metadata'], sizes['D+']['metadata'])

        for g, after_name, scale_name in [('D+', 'after', 'scale'), ('E1', 'after-E1', 'scale-E1')]:
            with self.subTest(profile=g):
                stamp = builds[g]
                after_doc = data(after_name)
                scale_doc = data(scale_name)
                acceptance.same_build(stamp, after_doc, scale_doc, compared['builds'][g])
                self.assertEqual(after_doc['probe'], sha((retention.FIXTURES/'XZLua.cs.txt').read_bytes()))
                self.assertEqual(len(after_doc['normal']), 3)
                self.assertEqual(retained(after_doc['normal'], 'registered'), 0)
                self.assertEqual(retained(after_doc['normal'], 'many'), 1564 * 1024)
                self.assertLessEqual(retained(after_doc['normal'], 'settled'), 8 * 1024)

                # 4-way D3D11 replay
                runs = compared['runs']['1000'][g]
                self.assertEqual(retained([r['stages'] for r in runs], 'repeat'), 0)
                priv = median(r['stages']['repeat']['private'] - r['stages']['empty']['private'] for r in runs)
                ws = median(r['peakWorking'] for r in runs)
                commit = median(r['peakCommit'] for r in runs)
                self.assertLess(priv, z_priv)
                self.assertLess(ws, z_ws)
                self.assertLess(ws, a_ws)
                self.assertLess(commit, z_commit)

                # Sizes & cold-start
                self.assertEqual(sizes[g]['codeBytes'],
                                 sum(sum(s.values()) for s in sizes[g]['sections'].values()))
                self.assertLess(sizes[g]['gameAssembly'], sizes['Z']['gameAssembly'])
                self.assertLess(sizes[g]['gameAssembly'], sizes['A']['gameAssembly'])
                spread_ms = median(r['stages']['spread']['ticks'] * 1000.0 / r['frequency']
                                   for r in scale_doc['runs']['player']['1000'])
                self.assertLess(spread_ms, 10.0)
                self.assertEqual(scale_doc['aot']['layoutDefinitions'], 0)
                for r in scale_doc['runs']['player']['1000']:
                    self.assertEqual(r['stages']['one']['fields'], 0)

                # Cross-frame lifetime & owner audits (Player & Editor)
                life = data(f'lifetime-{g}')
                acceptance.same_build(stamp, life)
                for host, name in [('player', f'audit-{g}'), ('editor', f'editor-{g}')]:
                    doc = data(name)
                    acceptance.same_build(stamp, doc)
                    for mode in ('fixed', 'grow'):
                        row = life[host][mode]
                        self.assertEqual(len(row['released']), 18)
                        self.assertEqual(row['weak'][3], 0)
                        audit = doc[host][mode]['audit']
                        post = audit['post2']
                        self.assertGreater(post['frame'], audit['inline']['frame'])
                        self.assertEqual((post['plans'], post['owners']), (0, []))


if __name__ == '__main__':
    unittest.main()
