"""Replay GC evidence without a Unity installation, distribution ZIPs or old build trees."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

import gc_report as gc
from freeze import ROOT
from workdirs import scratch


class GcEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads((ROOT/'reports/gc60.json').read_text('utf8'))
        cls.profiles = cls.doc['profiles']

    def test_reproduce_summary_and_match_bench(self):
        self.assertEqual(gc.markdown(self.doc), (ROOT/'reports/GC60.md').read_text('utf8'))
        self.assertEqual(len(gc.CASES), 60)
        self.assertEqual(set(self.profiles), {'A','D','D+','E1','E2'})

    def test_missing_values_cannot_pass_as_zero(self):
        for mode,channel,key,value in [
            ('release','bytes','empty',1),
            ('release','bytes','single',0),
            ('release','bytes','collected',0),
            ('release','bytes','positive',63999),
            ('release','bytes','26',-1),
            ('dev','events','positive',0),
            ('dev','events','47',16384),
            ('editor','events','single',0),
            ('editor','events','dynamic',0),
        ]:
            with self.subTest(mode=mode,key=key):
                run = deepcopy(self.profiles['D+'][mode][0])
                run[channel][key][1] = value
                with self.assertRaises(ValueError):
                    gc.validate_run(mode,run)

    def test_incomplete_or_mismatched_evidence(self):
        for mutate in [
            lambda g: g['release'].pop(),
            lambda g: g['dev'][0]['events'].pop('60'),
            lambda g: g['dev'][0]['bytes']['35'].pop(),
            lambda g: g['assemblies'].update(release=g['assemblies']['dev']),
            lambda g: g.update(plugin='wrong'),
            lambda g: g.update(package='wrong'),
        ]:
            doc = deepcopy(self.doc)
            mutate(doc['profiles']['D'])
            with self.assertRaises(ValueError):
                gc.validate(doc)

    def test_balance_duration_and_checkpoints(self):
        for column,value in [(0,0),(7,1),(8,1),(9,0),(10,299999)]:
            run = deepcopy(self.profiles['E1']['soak'])
            run['memory'][-1][column] = value
            with self.assertRaises(ValueError):
                gc.validate_run('release',run,sustained=True)
        with self.assertRaises(ValueError):
            gc.validate_run('release',self.profiles['A']['release'][0],sustained=True)

    def test_occasional_allocation_survives_zero_median(self):
        item = deepcopy(self.profiles['D+'])
        for run in item['release']:
            run['bytes']['37'] = [0]*5
        self.assertNotIn('37',gc.nonzero(item,'release'))
        item['release'][2]['bytes']['37'][1] = 16
        self.assertIn('37',gc.nonzero(item,'release'))

    def test_hot_typed_calls(self):
        # The thread-scoped channel can attribute an event to this workload.
        # Process-wide bytes also include unrelated threads, so check medians.
        for g,item in self.profiles.items():
            for key in ('typed','11','17','28','34','35'):
                with self.subTest(group=g,key=key):
                    for mode in ('editor','dev'):
                        self.assertEqual(max(gc.samples(item,mode,key)),0)
                    self.assertEqual(gc.median(gc.samples(item,'release',key)),0)

    def test_log_requires_host_completion_and_unique_rows(self):
        wanted = self.profiles['E1']['release'][0]
        rows = ['XZMODE|'+self.doc['unity']+'|False|False']
        for key,values in wanted['bytes'].items():
            n = self.doc['iterations'][key]
            b = ','.join(map(str,values))
            events = ','.join(['-1']*len(values))
            rows.append(f'XZGC|{key}|{n}|{b}|{events}')
        rows += ['XZMEM|'+'|'.join(map(str,point)) for point in wanted['memory']]
        rows.append('XZRESULT|gc60-ok')
        with scratch() as work:
            log = Path(work)/'gc.log'
            log.write_text('\n'.join(rows),encoding='utf8')
            self.assertEqual(gc.parse(log,'release'),wanted)
            for bad in [rows[:-1],rows+[rows[2]],rows+['XZFAIL|shutdown'],
                        [rows[0].replace('False|False','False|True'), *rows[1:]],
                        [rows[0], rows[1].replace('|1000|','|999|'), *rows[2:]]]:
                log.write_text('\n'.join(bad),encoding='utf8')
                with self.assertRaises(ValueError):
                    gc.parse(log,'release')


if __name__ == '__main__':
    unittest.main()
