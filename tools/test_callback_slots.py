"""Offline checks for the four shared callback paths and the Win64 memory captures."""
from statistics import median
import unittest

import acceptance
import lifetime
from freeze import ROOT, sha
from matrix import CANDIDATES
import parity
import scale
import scale_peak
import upm


HERE = ROOT/'reports/slots'
BEFORE = ROOT/'reports/memory'
read = acceptance.read


def increment(profile, phase, metric):
    runs = profile['runs']['player']['1000']
    return median(r['stages'][phase][metric]-r['stages']['empty'][metric] for r in runs)


class CallbackSlots(unittest.TestCase):
    def test_same_plans_and_contract(self):
        scripts = acceptance.source_stamps()
        stamps = read(HERE/'builds.json')
        self.assertEqual(stamps['protocol'],upm.PROTOCOL)
        old = read(BEFORE/'parity.json')
        now = read(HERE/'parity.json')
        self.assertEqual(now['fixtures'],{k:sha(p.read_bytes()) for k,p in parity.INPUT_FILES.items()})
        self.assertEqual(now['differences'],[])
        self.assertEqual((now['cases'],now['hosts'],now['bindingEnvironments']),(809,8,2))
        self.assertEqual(now['schema'],parity.SCHEMA)
        for group in CANDIDATES:
            stamp = stamps['profiles'][group]
            profile = now['profiles'][group]
            previous = old['profiles'][group]
            acceptance.same_build(stamp,profile)
            self.assertFalse(profile['control'])
            self.assertEqual(profile['plugin'],previous['plugin'])
            for source in ('CallbackSlots.cs','MethodDescription.cs','Accessors.cs'):
                self.assertEqual(scripts[group]['XLua/Src/XZLua/'+source],
                                 sha((ROOT/'runtime'/source).read_bytes()))
            for host in parity.HOSTS:
                self.assertEqual(profile[host]['observations'],previous[host]['observations'])
                self.assertEqual(profile[host]['reusedInputs'],32)

    def test_scale(self):
        current = read(HERE/'scale.json')
        old = read(BEFORE/'dplus/types.json')['D+']
        acceptance.same_build(read(HERE/'builds.json')['profiles']['D+'],current)
        for key in ('probe','sources','plugin','marker','signatureBytes','generatedBytes'):
            self.assertEqual(current[key],old[key])
        for n in (0,50,1000):
            runs = current['runs']['player'][str(n)]
            self.assertEqual(len(runs),3)
            for run in runs:
                scale.verify(run,n,True,False,native_fields=True)
                if n:
                    self.assertEqual(run['stages']['spread']['prepared'],2*n)
        for phase, metric, bound in [('spread','private',0.85),('spread','managed',0.60),
                                     ('closed','private',0.80)]:
            self.assertLess(increment(current,phase,metric),bound*increment(old,phase,metric))

    def test_retention(self):
        traces = read(HERE/'retention.json')
        old = read(BEFORE/'dplus/types.json')['D+']
        current = read(HERE/'scale.json')
        first = {}
        slots = set()
        for key,profile in [('old',old),('D+',current)]:
            record = traces[key]
            acceptance.same_build(profile,record['build'])
            self.assertEqual(record['probe'],sha((HERE/'RetentionProbe.cs.txt').read_bytes()))
            for tag in ('usual','reflect','phases'):
                lines = record['logs'][tag]['lines']
                self.assertEqual(lines[-1],'XZRESULT|scale-ok')
                counts = [int(l.split('|')[1]) for l in lines if l.startswith('XSLOTS|')]
                self.assertEqual(len(counts),4)
                slots.update(counts)
                self.assertEqual(sum(l.startswith('XWEAK|') for l in lines),4)
            phases = record['logs']['phases']['lines']
            first[key] = {label:int(next(l for l in phases if l.startswith('XZSTAGE|'+label+'|')).split('|')[4])
                          for label in ('phase0','scope0')}
        self.assertEqual(len(slots),1)
        self.assertGreater(min(slots),18000)
        for label in first['D+']:
            self.assertLess(first['D+'][label],first['old'][label]*0.5)

    def test_lifetime(self):
        data = read(HERE/'lifetime.json')
        acceptance.same_build(read(HERE/'scale.json'),data)
        self.assertEqual(data['fixture'],sha(lifetime.fixture().encode()))
        self.assertFalse(data['baseline'] or data['linear'])
        for host in parity.HOSTS:
            for case in ('fixed','grow'):
                row = acceptance.summarize(data[host][case])
                self.assertEqual(row['outstanding'],0)
                self.assertEqual((row['attempts'],row['aliasHits']),(32,112))
                self.assertEqual(row['weak'][0],54)
                self.assertGreater(row['weak'][2],0)
                self.assertEqual(row['weak'][1::2],[0,0])

    def test_graphics(self):
        doc = read(HERE/'process.json')
        old = read(BEFORE/'dplus/process.json')
        self.assertEqual(doc['fixtures'],old['fixtures'])
        self.assertEqual(doc['builds']['A'],old['builds']['A'])
        acceptance.same_build(read(HERE/'scale.json'),doc['builds']['D+'])
        self.assertEqual(doc['flags'],old['flags'])
        for group in ('D+','A'):
            runs = doc['samples'][group]
            self.assertEqual(len(runs),3)
            for sample in runs:
                self.assertTrue(sample['device'].startswith('XZDEVICE|Direct3D11|'))
                for case in ('mixed','resident','large'):
                    self.assertEqual(sample['loads'][case]['gc']==0,group=='D+')
        for i in (4,5):
            def peak(g):
                return median(row['loads']['large']['post'][i] for row in doc['samples'][g])
            self.assertLess(peak('D+'),0.8*peak('A'))

    def test_scale_peaks(self):
        docs = read(BEFORE/'dplus/types.json')
        docs['old'] = docs['D+']
        docs['D+'] = read(HERE/'scale.json')
        for filename in ('peaks.json','repro.json'):
            with self.subTest(filename):
                self.check_capture(read(HERE/filename),docs,filename=='repro.json')

    def check_capture(self,peaks,docs,rebuilt):
        self.assertEqual(peaks['flags'],scale_peak.FLAGS)
        self.assertEqual(set(peaks['builds']),set(docs))
        devices = set()
        for key,doc in docs.items():
            for name in ('plugin','probe','sources'):
                self.assertEqual(peaks['builds'][key][name],doc[name])
            if key!='A' or not rebuilt:
                self.assertEqual(peaks['builds'][key]['assembly'],doc['assembly'])
            self.assertEqual(len(peaks['samples'][key]),3)
            for row in peaks['samples'][key]:
                devices.add(row['device'])
                self.assertGreater(row['peakWorking'],0)
                self.assertGreaterEqual(row['peakCommit'],row['private']['spread'])
        self.assertEqual(len(devices),1)
        for metric in ('peakCommit','peakWorking'):
            def high(g):
                return median(row[metric] for row in peaks['samples'][g])
            self.assertLess(high('D+'),high('old'))
