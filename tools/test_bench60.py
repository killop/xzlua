"""Replay the complete Win64 comparison including the xLua reference."""
import copy
import csv
import io
import json
import unittest

import bench60
import extended
from freeze import ROOT

REPORTS = ROOT/'reports'


class ExtendedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads((REPORTS/'bench60.json').read_text('utf8'))

    def test_raw_extension_rejects_partial_or_wrong_results(self):
        specs = extended.cases()
        lines = ['EXT|10000000', *[f'{i}|{n}|{value}|1,2,3,4,5' for i,n,value in specs], 'DONE_OK']
        self.assertEqual(extended.parse('\n'.join(lines))[1], [[1,2,3,4,5]]*20)
        for replaced in (lines[2], lines[1].replace('|1,2,3','|0,2,3'),
                         lines[1][:-2], lines[1].replace('|1560000|','|1|')):
            with self.assertRaises(ValueError):
                extended.parse('\n'.join([lines[0],replaced,*lines[2:]]))

    def test_release_evidence_matches_both_suites(self):
        # A report from another build must not certify the current packages.
        core = json.loads((REPORTS/'bench.json').read_text('utf8'))
        self.assertEqual(self.doc['core'],core)

    def test_scope_and_units(self):
        report = bench60.prepare(self.doc)
        self.assertEqual(len(report['rows']),60)
        self.assertEqual(report['rows'][38]['unit'],'μs/帧')
        self.assertEqual(report['rows'][59]['unit'],'μs/批')
        self.assertTrue(self.doc['core']['stamps']['A']['wraps'])
        for g in bench60.GROUPS:
            self.assertEqual([r['ns'][g] for r in report['rows'][:40]],self.doc['core']['medians'][g])
            ticks = self.doc['ticks'][0][g][0]
            batch = self.doc['cases'][0][1]
            self.assertAlmostEqual(report['rows'][40]['samples'][g][0],
                                   sorted(ticks)[2]/self.doc['frequency']*1e9/batch)
        self.assertEqual(bench60.compare(report['rows'],'A','A'),(1.0,0,60,0,0))

    def test_budget_includes_extra_cases_before_unit_conversion(self):
        rows = bench60.prepare(self.doc)['rows']
        for row in rows:
            row['ns'] = dict.fromkeys(bench60.GROUPS,100.0)
        self.assertEqual(bench60.budgets(rows)['E2'],([],[],False))
        rows[59]['ns']['E2'] = 112
        rows[40]['ns']['E2'] = 106
        self.assertEqual(bench60.budgets(rows)['E2'],([41,60],[60],True))
        self.assertEqual(bench60.budgets(rows)['E1'],([],[],False))
        with self.assertRaises(ValueError):
            bench60.budgets(rows[:-1])

    def test_xlua_gate_is_strict_and_uses_unrounded_medians(self):
        rows = bench60.prepare(self.doc)['rows']
        for row in rows:
            row['ns']['E1'] = row['ns']['A'] * 0.9999999
        self.assertEqual(bench60.xlua_gaps(rows,'E1'),[])
        rows[35]['ns']['E1'] = rows[35]['ns']['A']
        rows[59]['ns']['E1'] = rows[59]['ns']['A'] * 1.0000001
        self.assertEqual(bench60.xlua_gaps(rows,'E1'),[36,60])
        with self.assertRaises(ValueError):
            bench60.xlua_gaps(rows[:-1],'E1')

    def test_missing_xlua_or_changed_inputs(self):
        for mutate in (lambda d:d['ticks'][0].pop('A'),
                       lambda d:d['ticks'][2]['E1'][0].pop(),
                       lambda d:d['cases'][0].__setitem__(1,1),
                       lambda d:d.update(script='0'*64)):
            broken=copy.deepcopy(self.doc)
            mutate(broken)
            with self.assertRaises(ValueError):
                extended.trials(broken)

    def test_speed_report_uses_xlua_time_as_numerator(self):
        data = bench60.prepare(self.doc)
        table = list(csv.reader(io.StringIO(bench60.speed_csv(data).lstrip('\ufeff'))))
        self.assertEqual(table[0],['编号','用例',*[f'{name} (×)' for name in bench60.NAMES.values()]])
        self.assertEqual(len(table),61)
        for row,record in zip(data['rows'],table[1:],strict=True):
            self.assertEqual(record[:2],[str(row['id']),row['title']])
            for g,value in zip(bench60.NAMES,record[2:],strict=True):
                self.assertAlmostEqual(float(value),row['ns']['A']/row['ns'][g],places=8)

    def test_small_differences_from_baseline(self):
        self.assertEqual([bench60.speed_label(v) for v in (0.997,1,1.003)],['0.997×','1.00×','1.003×'])

    def test_speed_summary_uses_geometric_mean(self):
        data = bench60.prepare(self.doc)
        for row in data['rows']:
            row['ns']['E2'] = row['ns']['A'] * (0.5 if row['id']<=40 else 4)
        report = bench60.markdown(data)
        self.assertIn('| XZLua JIT（E2） | 1.00× | 2.00× | 0.25× |',report)
        self.assertIn('| 01 | 实例整数字段读 | 1.00× |',report)

    def test_reproducible_report(self):
        outputs = bench60.render(self.doc)
        for name, expected in outputs.items():
            self.assertEqual((REPORTS/name).read_text('utf8'),expected)
        table = list(csv.reader(io.StringIO(outputs['Bench60.csv'])))
        self.assertEqual(len(table),481)
        self.assertTrue(all(len(row)==17 for row in table))
        self.assertNotIn('@@DATA@@',outputs['Bench60.html'])
