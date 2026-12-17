"""Verify 0.2.10 native object storage, lazy Il2CppClass discovery, lean Player and benchmarks."""
import csv
import math
import unittest
from statistics import median

import acceptance
import binding_bench
import parity
import registration
import retention
import scale_bench
import sources
import upm
import upstream
from freeze import ROOT, sha

HERE = ROOT/'reports/native'
PREVIOUS = ROOT/'reports/demand'
DIST = ROOT/'dist/0.2.10/upm'


def data(name, folder=HERE):
    return acceptance.read(folder/(name+'.json'))


def retained(rows, phase):
    return median(r[phase]['managed'] - r['empty']['managed'] for r in rows)


class NativeRuntimeTests(unittest.TestCase):
    def test_release_and_distribution(self):
        builds = data('builds')
        self.assertEqual(acceptance.current_build()['native']['inputs'], acceptance.ledger_native_inputs())
        self.assertEqual(sha((HERE/'builds.json').read_bytes()),
                         acceptance.read(ROOT/'reports/portable/builds.json')['previousBuilds'])
        self.assertEqual(builds['previousBuilds'], sha((PREVIOUS/'builds.json').read_bytes()))
        self.assertEqual(builds['protocol'], upm.PROTOCOL)
        stamp = acceptance.source_stamps('native/builds.json')
        if DIST.is_dir():
            val = acceptance.read(DIST/'validation.json')
            self.assertEqual(val['native'], builds['native'])
            for g, engine in parity.CANDIDATES.items():
                record = builds['profiles'][g]
                self.assertTrue(record['version'].startswith('0.2.10-'))
                if engine:
                    self.assertEqual(record['plugin'], builds['native']['dlls'][engine])
                else:
                    self.assertEqual(record['plugin'], data('builds', PREVIOUS)['profiles'][g]['plugin'])
                for path, digest in record['changes'].items():
                    self.assertEqual(stamp[g][path], digest)
                upm.verify(DIST, val['profiles'][g])
                acceptance.same_build(record, data('parity')['profiles'][g], data('scale60')['builds'][g])
                # SignatureLoader must remain optional in its own auto-referenced assembly.
                tag = engine or 'standard'
                pkg = DIST/tag/upm.NAME/'Runtime'
                self.assertTrue((pkg/'SignatureLoader/XZLua.SignatureLoader.asmdef').is_file())
                self.assertTrue((pkg/'SignatureLoader/SignatureLoader.cs').is_file())
                self.assertFalse((pkg/'SignatureLoader.cs').exists())

    def test_upstream_projection(self):
        proof = data('upstream')
        self.assertEqual(proof['status'], 'reconstructed')
        self.assertEqual(proof['candidate'], upstream.ZLUA)
        self.assertEqual(proof['lockDigest'], sha(upstream.ZLOCK.read_bytes()))
        self.assertEqual(set(proof['bindingInputs']), set(upstream.ZBINDINGS))
        stamps = acceptance.source_stamps('native/builds.json')
        for key, entry in proof['bindingInputs'].items():
            self.assertEqual(entry['old'], entry['candidate'])
            for g in parity.CANDIDATES:
                self.assertEqual(stamps[g]['XLua/Src/XZLua/'+key], entry['candidate'])

    def test_lean_runtime_and_per_env_isolation_guards(self):
        store_src = (ROOT/'native/native_store.inl').read_text('utf8')
        types_src = (ROOT/'native/native_types.inl').read_text('utf8')
        self.assertIn('struct NativeObjectStore', store_src)
        self.assertIn('mono_gc_register_root', (ROOT/'native/layout.cpp').read_text('utf8'))
        self.assertIn('xzlua_native_import_type', types_src)
        self.assertIn('xzlua_native_action_fast', types_src)
        # TemplateEngine and TypeExtensions must not reintroduce runtime Regex or LINQ.
        if DIST.is_dir():
            pkg = DIST/'bridge'/upm.NAME/'Runtime'
            tpl = (pkg/'TemplateEngine/TemplateEngine.cs').read_text('utf-8-sig')
            self.assertNotIn('System.Text.RegularExpressions', tpl)
            self.assertNotIn('System.Linq', tpl)
            self.assertNotIn('System.Linq', (pkg/'TypeExtensions.cs').read_text('utf-8-sig'))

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

    def test_runtime_gaps_resolved(self):
        new, old = data('after'), data('after', PREVIOUS)
        sizes, compared = data('sizes'), data('comparison')
        scale_new, scale_old = data('scale'), data('scale', PREVIOUS)
        acceptance.same_build(data('builds')['profiles']['D+'], new, scale_new, compared['builds']['D+'])
        self.assertEqual(new['probe'], sha((retention.FIXTURES/'XZLua.cs.txt').read_bytes()))
        self.assertEqual((new['types'], new['probe']), (old['types'], old['probe']))
        self.assertEqual(len(new['normal']), 3)
        # Gap 1: 0 KiB registered & D3D11 repeat managed delta; 1,564 KiB at 50k live instances.
        self.assertEqual(retained(new['normal'], 'registered'), 0)
        self.assertEqual(retained(new['normal'], 'many'), 1564 * 1024)
        self.assertEqual(retained([r['stages'] for r in compared['runs']['1000']['D+']], 'repeat'), 0)
        for phase in ('registered', 'temporary', 'many', 'settled'):
            self.assertLess(retained(new['normal'], phase), retained(old['normal'], phase))
        # Private commit and peak working set must remain strictly below ZLua.
        d_priv = median(r['stages']['repeat']['private'] - r['stages']['empty']['private'] for r in compared['runs']['1000']['D+'])
        z_priv = median(r['stages']['repeat']['private'] - r['stages']['empty']['private'] for r in compared['runs']['1000']['Z'])
        self.assertLess(d_priv, z_priv)
        self.assertLess(median(r['peakWorking'] for r in compared['runs']['1000']['D+']),
                        median(r['peakWorking'] for r in compared['runs']['1000']['Z']))
        # Gap 2: Player size cut >1 MiB vs 0.2.9 and GameAssembly.dll smaller than ZLua.
        self.assertEqual(sizes['0.2.9'], data('sizes', PREVIOUS)['D+'])
        self.assertLess(sizes['D+']['player'], sizes['0.2.9']['player'] - 1024 * 1024)
        self.assertLess(sizes['D+']['gameAssembly'], sizes['Z']['gameAssembly'])
        # Gap 3: 999-type spread cold-start and hot repeat strictly faster than 0.2.9.
        def stage_ms(doc, stage):
            return median(r['stages'][stage]['ticks'] * 1000.0 / r['frequency'] for r in doc['runs']['player']['1000'])
        self.assertLess(stage_ms(scale_new, 'spread'), 10.0)
        self.assertLess(stage_ms(scale_new, 'spread'), stage_ms(scale_old, 'spread'))
        self.assertLess(stage_ms(scale_new, 'repeat'), stage_ms(scale_old, 'repeat'))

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

    def test_benchmarks(self):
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
        # D+, E1, E2 must all beat xLua 60/60 on IL2CPP Player.
        for g in ('D+', 'E1', 'E2'):
            self.assertEqual(sum(v >= 1.0 for v in doc['player'][g]['speed']), 60)
        # 11-op: D+ and E2 must beat stock ZLua 11/11 on both hosts.
        ops = data('ops')
        acceptance.same_build(data('builds')['profiles']['D+'], ops['D+']['build'])
        acceptance.same_build(data('builds')['profiles']['E2'], ops['E2']['build'])
        binding_bench.require_zlua(ops, ('D+', 'E2'))
        for host, n in [('player', 10), ('editor', 5)]:
            for g in ('A', 'Z', 'D+', 'E2'):
                self.assertEqual(len(ops[g][host]), n)


if __name__ == '__main__':
    unittest.main()
