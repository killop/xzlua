"""Recompute the Editor call-cost report from the recorded observations."""
import csv
import json
from statistics import median
import unittest

import bench60
import boundary_probe as probe
from freeze import ROOT


REPORT = ROOT/'reports/boundary'


def table(name):
    with (REPORT/name).open(encoding='utf-8-sig',newline='') as stream:
        return list(csv.reader(stream))


class EditorBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((REPORT/'samples.json').read_text('utf8'))

    def test_same_runtime_and_behavior(self):
        builds = json.loads((ROOT/'reports/mono/scale60.json').read_text('utf8'))['builds']
        self.assertEqual(self.data['builds'],builds)
        self.assertEqual(builds['A']['plugin'],builds['D']['plugin'])
        self.assertEqual(self.data['tag'],probe.TAG_HASH)
        controls = json.loads((ROOT/'reports/mono/parity.json').read_text('utf8'))['profiles']
        for g in probe.GROUPS[1:]:
            trial = self.data['behavior'][g]
            self.assertEqual(trial['cases'],809)
            for name in ('observations','typedCalls','reflectedCalls'):
                self.assertEqual(trial[name],controls[g]['editor'][name])

    def test_paired_costs(self):
        records = self.data['boundary']
        matrix = table('Boundary.csv')
        self.assertEqual(len(matrix),1+len(probe.COMMON)+len(probe.PROBES)+len(probe.STEPS))
        for index,g in enumerate(probe.GROUPS,1):
            runs = records[g]
            keys = probe.COMMON + ([] if g=='A' else probe.PROBES)
            self.assertEqual(len(runs),5)
            for run in runs:
                self.assertEqual(list(run),keys)
                self.assertTrue(all(len(row)==7 and min(row)>0 for row in run.values()))
            expected = {k:[median(run[k]) for run in runs] for k in keys}
            for a,b in probe.STEPS:
                if a in keys and b in keys:
                    expected[a+'-'+b] = [median(run[a])-median(run[b]) for run in runs]
            self.assertEqual(probe.series(runs),expected)
            for row in matrix[1:]:
                self.assertEqual(row[index], f'{median(expected[row[0]]):.2f}' if row[0] in expected else '')

    def test_same_process_control(self):
        paired = self.data['pairedE1']
        self.assertEqual(set(paired),{'reference','tag'})
        for group in paired.values():
            self.assertEqual(len(group),8)
            for ns,gc in group:
                self.assertEqual(len(ns),60)
                self.assertEqual(len(gc),60)
                self.assertGreater(min(ns),0)
                self.assertGreaterEqual(min(gc),0)

    def test_editor60(self):
        runs = self.data['bench']
        stats = probe.aggregate(runs)
        rows = table('Editor60.csv')
        self.assertEqual(len(rows),61)
        for i,row in enumerate(rows[1:]):
            self.assertEqual(row[:2],[str(i+1),bench60.TITLES[i]])
            base = median(r[0][i] for r in runs['A'])
            for j,k in enumerate(stats):
                ns = median(r[0][i] for r in runs[k])
                self.assertEqual(row[2+j],f'{base/ns:.4f}×')
                self.assertEqual(row[2+j+len(stats)],f'{ns:.3f}')
                self.assertEqual(int(row[2+j+2*len(stats)]),max(r[1][i] for r in runs[k]))
        with self.assertRaises(ValueError):
            probe.aggregate(dict(runs,A=runs['A'][:-1]))
