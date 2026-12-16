"""Validate Win64 memory samples and package identity without launching Unity."""
import unittest

from acceptance import read, same_build
from freeze import ROOT, sha
import memory_runs as memory
import parity
import report
import upm


HERE = ROOT/'reports/memory'


class MemoryProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = read(HERE/'memory.json')
        cls.builds = read(HERE/'builds.json')['profiles']

    def test_workload_and_release_identity(self):
        doc = self.doc
        self.assertEqual(doc['platform'],'Win64 IL2CPP Release')
        self.assertEqual(doc['unity'],report.UNITY)
        self.assertEqual(doc['fixtures'],{k:sha(v.encode('utf8')) for k,v in memory.fixture().items()})
        self.assertEqual(set(doc['samples']),set(memory.GROUPS))
        self.assertEqual(doc['builds']['A']['plugin'],doc['builds']['D']['plugin'])
        old = read(HERE/'pilot.json')
        for g,build in self.builds.items():
            same_build(build,doc['builds'][g])
            self.assertEqual(set(build['changes']),{'XLua/Src/LuaEnv.cs','XLua/Src/XZLua/LuaGcPacing.cs'})
            self.assertEqual(build['changes']['XLua/Src/XZLua/LuaGcPacing.cs'],
                             sha((ROOT/'reports/shared/LuaGcPacing.v7.cs.txt').read_bytes()))
            self.assertEqual(build['plugin'],old[g]['player']['plugin'])
            same_build(read(ROOT/'reports/inputs/builds.json')['profiles'][g],old[g]['player'])
            self.assertTrue(build['version'].startswith('0.2.3-'))
        self.assertEqual(read(HERE/'builds.json')['protocol'],upm.PROTOCOL)
        self.assertEqual((HERE/'Memory.csv').read_text('utf-8-sig'),memory.csv_report(doc))

    def test_equal_work_and_counters(self):
        self.assertEqual(self.doc['runs'],5)
        for g,pairs in self.doc['samples'].items():
            self.assertEqual(len(pairs),self.doc['runs'])
            for pair in pairs:
                for run in pair.values():
                    self.assertGreater(run['control'],0)
                    self.assertGreaterEqual(run['positive'],64000)
                    self.assertGreaterEqual(run['empty'],0)
                    self.assertRegex(run['log'],'^[0-9a-f]{64}$')
                self.assertEqual(pair['life']['pacing'],'upstream' if g=='A' else 'ok')
                points = pair['life']['close']
                self.assertEqual(len(points),33)
                self.assertTrue(all(0<=alive<=i+1 and min(managed,private)>0
                                    for i,(alive,managed,private) in enumerate(points)))
                self.assertIsInstance(pair['load']['weakAlive'],bool)
                loads = pair['load']['loads']
                self.assertEqual(list(loads),list(memory.CASES))
                for name,r in loads.items():
                    self.assertEqual((r['steps'],r['interval'],r['width']),(10000,25,memory.CASES[name]))
                    self.assertGreaterEqual(min(r['allocated'],r['collections']),0)
                    self.assertEqual(r['stepUs'],sorted(r['stepUs']))
                    self.assertTrue(all(0<x<=y for x,y in zip(r['start'],r['peak'])))
                    self.assertLess(r['peak'][0]-r['start'][0],131072)
                self.assertGreaterEqual(loads['resident']['post'][0],16384)

    def test_pressure_regression(self):
        memory.verify_pressure(self.doc)
        for g in ('D','D+'):
            before = read(HERE/'pilot.json')[g]['record']['loads']['mixed']
            self.assertGreater(before['peak'][0],1024*1024)
        # The gate must reject a peak even if a subsequent drain recovers it.
        from copy import deepcopy
        damaged = deepcopy(self.doc)
        row = damaged['samples']['D+'][0]['load']['loads']['resident']
        row['peak'][0] = row['start'][0]+2048
        with self.assertRaisesRegex(ValueError,'Lua pressure'):
            memory.verify_pressure(damaged)

    def test_extended_work(self):
        result = read(HERE/'stress.json')
        self.assertEqual(result['profile'],'E2')
        same_build(self.builds['E2'],result['build'])
        self.assertEqual(result['fixtures'],{k:sha(v.encode('utf8')) for k,v in memory.fixture(1000000).items()})
        loads = result['sample']['loads']
        self.assertEqual(list(loads),list(memory.CASES))
        for name,row in loads.items():
            self.assertEqual((row['steps'],row['width'],row['interval']),(1000000,memory.CASES[name],25))
            self.assertLess(row['peak'][0]-row['start'][0],2048)
            self.assertLess(abs(row['post'][0]-row['start'][0]),64)

    def test_unchanged_editor_player_contract(self):
        now = read(HERE/'parity.json')
        prior = read(ROOT/'reports/inputs/parity.json')
        self.assertEqual(now['differences'],[])
        self.assertEqual(now['schema'],parity.SCHEMA)
        self.assertEqual((now['hosts'],now['cases']),(8,809))
        self.assertEqual(now['fixtures'],prior['fixtures'])
        for g,info in self.builds.items():
            current = now['profiles'][g]
            same_build(info,current)
            self.assertFalse(current['control'])
            for host in parity.HOSTS:
                self.assertEqual(current[host]['reusedInputs'],32)
                self.assertEqual(current[host]['observations'],prior['profiles'][g][host]['observations'])
