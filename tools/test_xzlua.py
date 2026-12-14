"""Replay the XZLua evidence and fail closed on misreported cases or probes."""
import json
import tempfile
import unittest
from pathlib import Path

import deliver
import package
import race
import report
import summary

ROOT = package.ROOT


class CandidateChecks(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((ROOT/'reports/validation.json').read_text('utf8'))

    def test_clean_package(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            target = Path(temp)
            package.assemble(target)
            src = target/'Assets/XLua/Src'
            self.assertFalse((src.parent/'Gen').exists())
            self.assertTrue((src/'XZLua/Binding.cs').exists())
            self.assertIn('RegisterScalar', (src/'ObjectTranslator.cs').read_text('utf-8-sig'))
            self.assertNotIn('GenWrap(wraps, save_path)',(src/'Editor/Generator.cs').read_text('utf-8-sig'))
            self.assertIn('events.Apply', (src/'MethodWarpsCache.cs').read_text('utf-8-sig'))
            with self.assertRaises(FileExistsError):
                package.assemble(target)

    def test_probes(self):
        self.assertEqual(set(self.doc['profiles']),set(race.CANDIDATES))
        for profile,meta in self.doc['profiles'].items():
            self.assertEqual(set(meta['runs']),{'editor','player'})
            for host,run in meta['runs'].items():
                deliver.validate(profile,host,run['raw'],run['counters'])

    def test_exported_players(self):
        builds=json.loads((ROOT/'reports/high.json').read_text('utf8'))
        self.assertEqual(set(builds),{'high','profiled'})
        for mode,versions in builds.items():
            self.assertEqual(set(versions),set(race.CANDIDATES))
            for profile,sample in versions.items():
                with self.subTest(mode=mode,profile=profile):
                    product=self.doc['profiles'][profile]
                    self.assertEqual(sample['profile'],profile)
                    self.assertIs(sample['development'],mode=='profiled')
                    self.assertEqual(sample['summary'],product['sha256'])
                    self.assertEqual(sample['plugin'],product['plugin'])
                    self.assertEqual(sample['settings'],['IL2CPP','Release','High'])
                    self.assertNotEqual(sample['binary'],product['assembly'])
                    deliver.validate(profile,'player',sample['raw'],sample['counters'],
                                     profiled=sample['development'])

    def test_missing_recorder_cannot_prove_zero_allocations(self):
        run=self.doc['profiles']['D']['runs']['player']
        with self.assertRaises(ValueError):
            deliver.validate('D','player',run['raw'],run['counters'],profiled=True)

    def test_wrong_branch_or_replay(self):
        run=self.doc['profiles']['E2']['runs']['player']
        for index,wrong in ((2,18193),(3,0),(4,0),(5,0),(6,0)):
            counters=run['counters'].copy()
            counters[index]=wrong
            with self.subTest(index=index),self.assertRaises(ValueError):
                deliver.validate('E2','player',run['raw'],counters)
        with self.assertRaises(ValueError):
            deliver.validate('E2','player',dict(run['raw'],fractionalResult=0.0),run['counters'])

    def test_race_rejects_bad_rows(self):
        lines=['ENGINE=Win64-IL2CPP LUA=Lua 5.3','METRIC|StartupMs|1','CHECK|OK|proxyOk=True']
        lines += [f'ROW|{i:02}. case|1|0' for i in range(1,41)] + ['DONE_OK']
        race.parse('\n'.join(lines))
        for replacement in ('ROW|02. case|1|0','ROW|01. case|nan|0','ROW|01. case|0|0',''):
            lines[3]=replacement
            with self.assertRaises(ValueError):
                race.parse('\n'.join(lines))

    def test_one_loss_blocks_a_sweep(self):
        runs=[{p:dict(ns=[1.0 if p in race.CANDIDATES else 2.0]*40)
               for p in race.GROUPS} for _ in race.ORDER]
        for row in runs:
            row['E2']['ns'][13]=2.1
        _,pairs=race.compare(runs)
        observed=pairs['E2/C2']
        self.assertLess(observed['timeRatio'],1)
        self.assertEqual(observed['wins'],39)
        self.assertEqual(observed['slower'],[14])
        with self.assertRaises(ValueError):
            race.compare(runs[:-1])

    def test_budget_is_separate_from_wins(self):
        self.assertEqual(summary.budget([10.5,10.6,11,12,0.4],[10,10,10,10,0.1],1.0),
                         ([2,3,4],[4],True))
        self.assertEqual(summary.budget([10.9],[10],1.03),([1],[],False))
        self.assertEqual(summary.budget([10.4],[10],1.04),([],[],True))

    def test_full_race(self):
        doc=json.loads((ROOT/'reports/bench.json').read_text('utf8'))
        self.assertEqual(summary.render(doc),(ROOT/'reports/Win64.md').read_text('utf8'))
        self.assertEqual([tuple(k) for k in doc['order']],race.ORDER)
        self.assertEqual(doc['workload'],report.files(race.TEST))
        self.assertEqual(len(set(doc['labels'])),40)
        for order,row in zip(race.ORDER,doc['runs']):
            self.assertEqual(list(row),list(order))
        for p in race.CANDIDATES:
            self.assertEqual(doc['stamps'][p]['assembly'],self.doc['profiles'][p]['benchmarkAssembly'])
            self.assertEqual(doc['stamps'][p]['dll'],self.doc['profiles'][p]['plugin'])
            self.assertFalse(doc['stamps'][p]['wraps'])
        medians,pairs=race.compare(doc['runs'])
        self.assertEqual(medians,doc['medians'])
        self.assertEqual(pairs,doc['comparisons'])
        self.assertEqual(doc['allFaster'],all(p['wins']==40 for p in pairs.values()))


if __name__=='__main__':
    unittest.main()
