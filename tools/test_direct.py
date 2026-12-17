"""Check the published direct comparison, including the unmodified DLL control."""
import math
import unittest

import acceptance
import binding_bench
import parity
import sources
import upstream
from freeze import ROOT, sha

HERE = ROOT/'reports/direct'


class DirectTests(unittest.TestCase):
    def test_shared_packages(self):
        doc = acceptance.read(HERE/'builds.json')
        # These are the original 0.2.6 inputs. The current source stamps
        # and all prior build records are verified independently.
        current = acceptance.read(ROOT/'reports/lean/builds.json')
        self.assertEqual(acceptance.current_build()['native']['inputs'],acceptance.ledger_native_inputs())
        self.assertEqual(sha((HERE/'builds.json').read_bytes()),current['previousBuilds'])
        layout = doc['profiles']['D+']['changes']['XLua/Src/XZLua/Layout.cs']
        self.assertRegex(layout,'^[0-9a-f]{64}$')
        for g,engine in parity.CANDIDATES.items():
            record = doc['profiles'][g]
            if engine:
                self.assertEqual(record['plugin'],doc['native']['dlls'][engine])
                self.assertEqual(record['changes'],{'XLua/Src/XZLua/Layout.cs':layout})
            else:
                self.assertEqual(record['changes'],{})
                self.assertEqual(record['plugin'],sha((upstream.VENDOR/'Assets/Plugins/x86_64/xlua.dll').read_bytes()))

    def test_route_contract(self):
        builds = acceptance.read(HERE/'builds.json')['profiles']
        control = acceptance.read(ROOT/'reports/compact/parity.json')
        current = acceptance.read(HERE/'parity.json')
        self.assertEqual(current['schema'],parity.SCHEMA)
        self.assertEqual(current['fixtures'],{k:sha(p.read_bytes()) for k,p in parity.ROUTE_FILES.items()})
        self.assertEqual((current['cases'],current['hosts'],current['differences']),(809,8,[]))
        for g in parity.CANDIDATES:
            record = current['profiles'][g]
            acceptance.same_build(builds[g],record)
            for host in parity.HOSTS:
                with self.subTest(group=g,host=host):
                    row = record[host]
                    self.assertEqual(row['observations'],control['profiles'][g][host]['observations'])
                    self.assertEqual((row['routeEnvironments'],row['reusedInputs']),(2,32))

    def test_direct_timings(self):
        builds = acceptance.read(HERE/'builds.json')['profiles']
        timings = acceptance.read(HERE/'ops.json')
        self.assertEqual(set(timings),{'Z','A',*parity.CANDIDATES})
        self.assertEqual(timings['Z']['build']['commit'],upstream.ZLUA)
        for g,data in timings.items():
            if g in builds:
                acceptance.same_build(builds[g],data['build'])
            for host,count in (('player',5),('editor',3)):
                rows = data[host]
                self.assertEqual(len(rows),count)
                for row in rows:
                    self.assertEqual(list(row),binding_bench.NAMES)
                    self.assertTrue(all(math.isfinite(v) and v>0 for v in row.values()))
        binding_bench.require_zlua(timings,['D+','E1','E2'])
        with self.assertRaisesRegex(ValueError,'player/D/field'):
            binding_bench.require_zlua(timings,['D'])

    def test_one_regression_blocks_a_faster_average(self):
        data = acceptance.read(HERE/'ops.json')
        for row,z in zip(data['E2']['editor'],data['Z']['editor']):
            row['cached'] = z['cached']*1.01
        with self.assertRaisesRegex(ValueError,'editor/E2/cached'):
            binding_bench.require_zlua(data,['D+','E1','E2'])
        del data['E1']
        with self.assertRaisesRegex(ValueError,'missing E1'):
            binding_bench.require_zlua(data,['E1'])

    def test_comparison_never_silently_drops_a_row(self):
        data = acceptance.read(HERE/'ops.json')
        for k in ('player','editor'):
            values = binding_bench.comparison(data)[k]
            self.assertEqual(set(values),set(data))
            self.assertEqual(set(values['Z'].values()),{1})
        del data['D']['player'][0]['params']
        with self.assertRaises(ValueError):
            binding_bench.comparison(data)

    def test_scale_and_gc_use_the_same_packages(self):
        timing = acceptance.read(HERE/'scale60.json')
        records = acceptance.read(HERE/'builds.json')['profiles']
        self.assertEqual(set(timing['builds']),{'A',*records})
        self.assertGreaterEqual(timing['runs'],3)
        for g,build in records.items():
            acceptance.same_build(build,timing['builds'][g])
        for host in parity.HOSTS:
            rows = timing[host]
            for g in timing['builds']:
                with self.subTest(group=g,host=host):
                    sample = rows[g]
                    for key in ('ns','speed','gc'):
                        self.assertEqual(len(sample[key]),60)
                    self.assertTrue(all(v>=0 for v in sample['gc']))
                    for i,speed in enumerate(sample['speed']):
                        self.assertGreater(speed,0)
                        self.assertAlmostEqual(speed,rows['A']['ns'][i]/sample['ns'][i])
