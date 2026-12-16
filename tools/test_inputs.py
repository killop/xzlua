"""Check the per-call input evidence without requiring Unity or an installed package."""
import csv
from statistics import geometric_mean
import unittest

import acceptance
import bench60
import binding_report
from freeze import ROOT, sha
from matrix import CANDIDATES
import parity
import upm


REPORT = ROOT/'reports/inputs'


def read_rows(name):
    with (REPORT/name).open(encoding='utf-8-sig',newline='') as stream:
        return list(csv.reader(stream))[1:]


class SharedInputs(unittest.TestCase):
    def test_same_package_and_observations(self):
        builds = acceptance.read(REPORT/'builds.json')
        self.assertEqual(builds['protocol'],upm.PROTOCOL)
        contract = acceptance.read(REPORT/'parity.json')
        reference = acceptance.read(ROOT/'reports/binding/parity.json')
        timings = acceptance.read(REPORT/'scale60.json')
        self.assertEqual(contract['fixtures'],{k:sha(v.read_bytes()) for k,v in parity.INPUT_FILES.items()})
        self.assertEqual(contract['schema'],parity.SCHEMA)
        self.assertEqual(contract['differences'],[])
        self.assertEqual((contract['cases'],contract['hosts'],contract['bindingEnvironments']),(809,8,2))
        for g in CANDIDATES:
            build = builds['profiles'][g]
            self.assertRegex(build['assets'],'^[0-9a-f]{64}$')
            self.assertEqual(build['plugin'],reference['profiles'][g]['plugin'])
            self.assertFalse(contract['profiles'][g]['control'])
            acceptance.same_build(build,contract['profiles'][g],timings['builds'][g])
            for host in parity.HOSTS:
                data = contract['profiles'][g][host]
                self.assertEqual(data['reusedInputs'],32)
                self.assertEqual(data['observations'],reference['profiles'][g][host]['observations'])
        stamps = acceptance.source_stamps()
        for filename in ('Inputs.cs','SignatureCalls.cs','Binding.cs','Indexer.cs','Accessors.cs'):
            key = 'XLua/Src/XZLua/'+filename
            hashes = {stamps[g][key] for g in CANDIDATES}
            self.assertEqual(hashes,{sha((ROOT/'runtime'/filename).read_bytes())})

    def test_xlua_baseline_and_allocations(self):
        timing = acceptance.read(REPORT/'scale60.json')
        prior = acceptance.read(ROOT/'reports/mono/scale60.json')
        self.assertEqual(timing['builds']['A'],prior['builds']['A'])
        self.assertGreaterEqual(timing['runs'],3)
        rows = []
        for host in parity.HOSTS:
            for key in ('A',*CANDIDATES):
                data = timing[host][key]
                self.assertEqual(len(data['ns']),60)
                self.assertGreater(min(data['ns']),0)
                self.assertEqual(len(data['gc']),60)
                self.assertEqual(data['gc'][17],0)
                ratios = [x/v for x,v in zip(timing[host]['A']['ns'],data['ns'])]
                self.assertEqual(data['speed'],ratios)
                self.assertAlmostEqual(data['mean'],geometric_mean(ratios))
        for i,title in enumerate(bench60.TITLES):
            for host in parity.HOSTS:
                values = [f"{timing[host][k]['speed'][i]:.3f}×" for k in ('A',*CANDIDATES)]
                rows.append([str(i+1),title,host,*values])
        self.assertEqual(rows,read_rows('Scale60.csv'))
        self.assertEqual([[str(v) for v in row] for row in binding_report.gc_rows(timing)],
                         read_rows('GC60.csv'))
