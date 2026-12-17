"""Verify 0.2.11 zero-alloc convergence, D+ packed speed, ARM64 portability, ABI fuse and P99 frametime."""
import csv
import math
from pathlib import Path
import unittest
from statistics import median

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

HERE = ROOT/'reports/portable'
PREVIOUS = ROOT/'reports/native'
DIST = ROOT/'dist/0.2.11/upm'
DIST_ASSETS = ROOT/'dist/0.2.11/assets'
DIST_ARM64 = ROOT/'dist/0.2.11/android-arm64'


def data(name, folder=HERE):
    return acceptance.read(folder/(name+'.json'))


def retained(rows, phase):
    return median(r[phase]['managed'] - r['empty']['managed'] for r in rows)


class PortableReleaseTests(unittest.TestCase):
    def test_release_and_distribution(self):
        builds = data('builds')
        self.assertEqual(acceptance.current_build()['native']['inputs'], acceptance.ledger_native_inputs())
        self.assertEqual(sha((HERE/'builds.json').read_bytes()),
                         acceptance.read(ROOT/'reports/platforms/builds.json')['previousBuilds'])
        self.assertEqual(builds['previousBuilds'], sha((PREVIOUS/'builds.json').read_bytes()))
        self.assertEqual(builds['protocol'], upm.PROTOCOL)
        stamp = acceptance.source_stamps('portable/builds.json')
        if DIST.is_dir():
            val = acceptance.read(DIST/'validation.json')
            val_assets = acceptance.read(DIST_ASSETS/'validation.json')
            self.assertEqual(val['native'], builds['native'])
            self.assertEqual(val_assets['native'], builds['native'])
            for g, engine in parity.CANDIDATES.items():
                record = builds['profiles'][g]
                self.assertTrue(record['version'].startswith('0.2.11-'))
                if engine:
                    self.assertEqual(record['plugin'], builds['native']['dlls'][engine])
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
                tag = engine or 'standard'
                pkg = DIST/tag/upm.NAME/'Runtime'
                self.assertTrue((pkg/'SignatureLoader/XZLua.SignatureLoader.asmdef').is_file())
                self.assertTrue((pkg/'SignatureLoader/SignatureLoader.cs').is_file())
                self.assertFalse((pkg/'SignatureLoader.cs').exists())
            # Default com.xzlua.runtime folder mirrors bridge (D+).
            self.assertEqual(
                upm.manifest(ROOT/'dist/0.2.11'/upm.NAME),
                upm.manifest(DIST/'bridge'/upm.NAME),
            )

    def test_upstream_projection(self):
        proof = data('upstream')
        self.assertEqual(proof['status'], 'reconstructed')
        self.assertEqual(proof['candidate'], upstream.ZLUA)
        self.assertEqual(proof['lockDigest'], sha(upstream.ZLOCK.read_bytes()))
        self.assertEqual(set(proof['bindingInputs']), set(upstream.ZBINDINGS))
        stamps = acceptance.source_stamps('portable/builds.json')
        for key, entry in proof['bindingInputs'].items():
            self.assertEqual(entry['old'], entry['candidate'])
            for g in parity.CANDIDATES:
                self.assertEqual(stamps[g]['XLua/Src/XZLua/'+key], entry['candidate'])

    def test_portable_native_sources_and_ios_jit_guard(self):
        platform_h = (ROOT/'native/platform.h').read_text('utf8')
        host_cpp = (ROOT/'native/host.cpp').read_text('utf8')
        layout_cpp = (ROOT/'native/layout.cpp').read_text('utf8')
        dispatch_inl = (ROOT/'native/standard_dispatch.inl').read_text('utf8')
        self.assertIn('ZLUA_VM_NATIVE_JIT', platform_h)
        self.assertIn('RTLD_NOLOAD', platform_h)
        self.assertNotIn('<windows.h>', host_cpp)
        self.assertNotIn('<windows.h>', layout_cpp)
        self.assertNotIn('MultiByteToWideChar', layout_cpp)
        self.assertIn('xzlua_probe_abi', layout_cpp)
        self.assertIn('xzlua_probe_invoke', host_cpp)
        self.assertIn('XZPod12', host_cpp)
        self.assertIn('packedAccessFast', dispatch_inl)
        self.assertTrue((ROOT/'native/posix_usocket.c').is_file())
        # iOS ARM64 must reject JIT builds deterministically.
        with scratch() as tmp:
            with self.assertRaises(ValueError):
                native.compile_vm(Path(tmp), jit=True, target='ios-arm64')

    def test_arm64_cross_compile_and_aapcs64_disassembly(self):
        arm64 = data('arm64')
        self.assertEqual(arm64['target'], 'android-arm64')
        self.assertEqual(arm64['apiLevel'], 21)
        self.assertTrue(arm64['iosJitGuardRejected'])
        if DIST_ARM64.is_dir():
            self.assertEqual(arm64, acceptance.read(DIST_ARM64/'arm64.json'))
            for eng in ('bridge', 'aot', 'jit'):
                row = arm64['engines'][eng]
                so = DIST_ARM64/row['path']
                self.assertTrue(so.is_file())
                self.assertEqual(so.stat().st_size, row['bytes'])
                self.assertEqual(sha(so.read_bytes()), row['sha256'])
            self.assertEqual(row['needed'], ['libc.so', 'libdl.so', 'libm.so'])
            self.assertTrue(row['aapcs64HfaVerified'])
            self.assertTrue(row['aapcs64Pod12Verified'])

    def test_contract_parity_and_registration(self):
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
        self.assertEqual(names['A']['plugin'], data('ops')['A']['build']['plugin'])
        for g in ('A', 'D+'):
            self.assertEqual(names[g]['probe'], sha(registration.PROBE.read_bytes()))
            for host in parity.HOSTS:
                self.assertEqual(names[g][host], 'registration-ok|12|20')

    def test_memory_size_and_cold_start_retained(self):
        new, old = data('after'), data('after', PREVIOUS)
        sizes, compared = data('sizes'), data('comparison')
        scale_new = data('scale')
        acceptance.same_build(data('builds')['profiles']['D+'], new, scale_new, compared['builds']['D+'])
        self.assertEqual(new['probe'], sha((retention.FIXTURES/'XZLua.cs.txt').read_bytes()))
        self.assertEqual((new['types'], new['probe']), (old['types'], old['probe']))
        self.assertEqual(len(new['normal']), 3)
        self.assertEqual(retained(new['normal'], 'registered'), 0)
        self.assertEqual(retained(new['normal'], 'many'), 1564 * 1024)
        self.assertEqual(retained([r['stages'] for r in compared['runs']['1000']['D+']], 'repeat'), 0)
        d_priv = median(r['stages']['repeat']['private'] - r['stages']['empty']['private'] for r in compared['runs']['1000']['D+'])
        z_priv = median(r['stages']['repeat']['private'] - r['stages']['empty']['private'] for r in compared['runs']['1000']['Z'])
        self.assertLess(d_priv, z_priv)
        self.assertLess(median(r['peakWorking'] for r in compared['runs']['1000']['D+']),
                        median(r['peakWorking'] for r in compared['runs']['1000']['Z']))
        self.assertEqual(sizes['0.2.10'], data('sizes', PREVIOUS)['D+'])
        self.assertEqual(sizes['D+']['codeBytes'],
                         sum(sum(s.values()) for s in sizes['D+']['sections'].values()))
        self.assertLess(sizes['D+']['gameAssembly'], sizes['Z']['gameAssembly'])
        spread_ms = median(r['stages']['spread']['ticks'] * 1000.0 / r['frequency']
                           for r in scale_new['runs']['player']['1000'])
        self.assertLess(spread_ms, 10.0)

    def test_ownership(self):
        stamp = data('builds')['profiles']['D+']
        life = data('lifetime-D+')
        acceptance.same_build(stamp, life)
        for host, name in [('player', 'audit-D+'), ('editor', 'editor-D+')]:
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

    def test_zero_alloc_convergence_and_benchmarks(self):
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
        # Item 5: D+, E1, E2 all 60/60 faster than xLua AND 60/60 zero-alloc on IL2CPP Player!
        for g in ('D+', 'E1', 'E2'):
            self.assertEqual(sum(v >= 1.0 for v in doc['player'][g]['speed']), 60)
            self.assertEqual(sum(v == 0 for v in doc['player'][g]['gc']), 60)
        # Editor Mono D+ and E2 also reach 60/60 zero-alloc after event string fix.
        for g in ('D+', 'E2'):
            self.assertEqual(sum(v == 0 for v in doc['editor'][g]['gc']), 60)
        # 11-op: D+ and E2 beat ZLua 11/11 on both hosts; D+ packed strictly > 1.05x.
        ops = data('ops')
        acceptance.same_build(data('builds')['profiles']['D+'], ops['D+']['build'])
        acceptance.same_build(data('builds')['profiles']['E2'], ops['E2']['build'])
        binding_bench.require_zlua(ops, ('D+', 'E2'))
        comp_z = binding_bench.comparison(ops, 'Z')
        self.assertGreater(comp_z['player']['D+']['packed'], 1.05)
        for host, n in [('player', 10), ('editor', 5)]:
            for g in ('A', 'Z', 'D+', 'E2'):
                self.assertEqual(len(ops[g][host]), n)

    def test_frametime_p99_and_abi_self_probe(self):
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
        # ABI self-probe fuse passed all 9 bits (0x7F required + pool + native types = 0x1FF).
        for row in (d, e1, e2):
            self.assertEqual(row['abiMask'], 0x1FF)
            self.assertEqual(row['gcCollections'], 0)
            self.assertEqual(row['gcMaxPauseMs'], 0.0)
        self.assertGreater(a['gcCollections'], 0)
        self.assertGreater(z['gcCollections'], 0)
        self.assertEqual(d['steadyAllocMaxBytes'], 0)
        self.assertEqual(d['steadyAllocTotalBytes'], 0)
        self.assertLess(d['p50Ms'], z['p50Ms'])
        # E1 & E2 crush both ZLua and xLua on P50, P99, and P99.9.
        for row in (e1, e2):
            self.assertLess(row['p50Ms'], z['p50Ms'])
            self.assertLess(row['p99Ms'], z['p99Ms'])
            self.assertLess(row['p999Ms'], z['p999Ms'])
            self.assertLess(row['p99Ms'], a['p99Ms'])
            self.assertLess(row['p999Ms'], a['p999Ms'])
        with (HERE/'frametime.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r['profile'] for r in rows], ['A', 'Z', 'D+', 'E1', 'E2'])
        for r in rows:
            self.assertEqual(float(r['p99Ms']), ft['profiles'][r['profile']]['summary']['p99Ms'])


if __name__ == '__main__':
    unittest.main()
