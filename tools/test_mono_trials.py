"""Recompute the Mono trial evidence without running Unity."""
import csv
import json
import unittest

import mono_trials as trials
import parity
from freeze import ROOT, sha
from matrix import CANDIDATES


def record(name):
    return json.loads((ROOT/'reports/mono'/name).read_text('utf8'))


class EditorTrials(unittest.TestCase):
    def test_release_controls(self):
        previous=json.loads((ROOT/'reports/binding/scale60.json').read_text('utf8'))
        timing=record('scale60.json')
        self.assertEqual(previous['builds'],timing['builds'])
        self.assertEqual(timing['runs'],3)
        contract=record('parity.json')
        self.assertEqual(contract['differences'],[])
        self.assertEqual(contract['schema'],parity.SCHEMA)
        self.assertEqual(contract['fixtures'],{k:sha(v.read_bytes()) for k,v in parity.PREVIOUS_FILES.items()})
        accepted=json.loads((ROOT/'reports/binding/parity.json').read_text('utf8'))
        for g in CANDIDATES:
            for h in parity.HOSTS:
                self.assertEqual(contract['profiles'][g][h]['observations'],
                                 accepted['profiles'][g][h]['observations'])
                data=timing[h][g]
                self.assertEqual(len(data['gc']),60)
                self.assertEqual(data['speed'],[a/b for a,b in zip(timing[h]['A']['ns'],data['ns'])])

    def test_arms(self):
        data=record('samples.json')
        cases=trials.CASES
        self.assertEqual(len(set(data['stamps'].values())),len(cases))
        for pos in range(len(cases)):
            self.assertEqual({trials.order(i)[pos] for i in range(len(cases))},set(cases))
            self.assertEqual(trials.order(pos+len(cases)),trials.order(pos)[::-1])
        checks=record('checks.json')
        ref=record('parity.json')['profiles']['E2']
        self.assertEqual(checks['reference'],ref['package'])
        for case in cases:
            result=checks['variants'][case]
            for key in ('observations','typedCalls','reflectedCalls'):
                self.assertEqual(result[key],ref['editor'][key])
            self.assertEqual(result['cases'],809)
            for run in data['samples'][case]:
                self.assertEqual(run['slots']>0,case in ('entry','both'))
                self.assertEqual(run['compiled']>0,case in ('emit','both'))
                self.assertEqual(len(run['firstUs']),9)
                self.assertEqual(len(run['firstEvents']),5)
                self.assertTrue(all(0<n<16384 for n in run['firstEvents']))
        summary=trials.aggregate(data,record('scale60.json')['editor']['A']['ns'])
        self.assertEqual(summary,record('summary.json'))
        with (ROOT/'reports/mono/Editor60.csv').open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.reader(stream))[1:]
        self.assertEqual(len(rows),60)
        for i,row in enumerate(rows):
            self.assertEqual(row[2:3+len(cases)],['1.000×']+[f"{summary[k]['vsXlua'][i]:.3f}×" for k in cases])

    def test_trial_inputs(self):
        files=record('inputs.json')
        for name,digest in files.items():
            # The historical measurements predate raw allocation batch export.
            source = 'reports/shared/scale_bench.v7.py.txt' if name=='tools/scale_bench.py' else name
            self.assertEqual(sha((ROOT/source).read_bytes()),digest,name)

    def test_controls_reject_short_samples(self):
        data=record('samples.json')
        data['samples']['emit'].pop()
        with self.assertRaisesRegex(ValueError,'incomplete matrix'):
            trials.aggregate(data,record('scale60.json')['editor']['A']['ns'])
