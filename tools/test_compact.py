"""Replay catalog, receiver, lifetime and process evidence from Win64 builds."""
from statistics import median
import unittest

import acceptance
from freeze import ROOT, sha
import lifetime
from matrix import CANDIDATES
import parity
import scale
import scale_peak
import upm


HERE = ROOT/'reports/compact'
BEFORE = ROOT/'reports/slots'
read = acceptance.read


class CompactBindings(unittest.TestCase):
    def test_shared_contract(self):
        packages = read(HERE/'builds.json')
        old, new = (read(path/'parity.json') for path in (BEFORE,HERE))
        self.assertEqual(packages['protocol'],upm.PROTOCOL)
        self.assertEqual(new['fixtures'],{k:sha(v.read_bytes()) for k,v in parity.INPUT_FILES.items()})
        self.assertEqual((new['cases'],new['hosts'],new['differences']),(809,8,[]))
        for group in CANDIDATES:
            a,b = old['profiles'][group],new['profiles'][group]
            acceptance.same_build(packages['profiles'][group],b)
            for field in ('marker','plugin','control'):
                self.assertEqual(a[field],b[field])
            for host in parity.HOSTS:
                for field in ('observations','reusedInputs','reflectedCalls'):
                    self.assertEqual(a[host][field],b[host][field])

    def test_deferred_work(self):
        evidence = read(HERE/'retention.json')
        probe = sha((HERE/'RetentionProbe.cs.txt').read_bytes())
        for capture in evidence.values():
            self.assertEqual(capture['probe'],probe)
        current = evidence['current']
        acceptance.same_build(read(HERE/'scale.json'),current['build'])
        for tag in ('phases','usual','reflect'):
            lines = current['logs'][tag]['lines']
            counts = [l for l in lines if l.startswith('XCAT|')]
            self.assertEqual(lines[-1],'XZRESULT|scale-ok')
            self.assertEqual(lines.count('XSLOTS|22062'),4)
            self.assertIn('XWEAK|3|00000000',lines)
            self.assertEqual(counts[-1],'XCAT|72000|4000')
            if tag=='phases':
                self.assertEqual(counts[:4],['XCAT|18000|0']*2+['XCAT|18000|1000']*2)

    def test_scale(self):
        old, new = (read(p/'scale.json') for p in (BEFORE,HERE))
        acceptance.same_build(read(HERE/'builds.json')['profiles']['D+'],new)
        for field in ('marker','plugin','sources','probe','signatureBytes','generatedBytes','factories'):
            self.assertEqual(old[field],new[field])
        for n in (0,50,1000):
            runs = new['runs']['player'][str(n)]
            self.assertEqual(len(runs),3)
            for run in runs:
                scale.verify(run,n,True,False,native_fields=True)
                if n:
                    self.assertEqual(run['stages']['spread']['prepared'],2*n)
        for stage in ('spread','closed'):
            for key in ('managed','private'):
                def added(doc):
                    return median(r['stages'][stage][key]-r['stages']['empty'][key]
                                  for r in doc['runs']['player']['1000'])
                self.assertLess(added(new),0.9*added(old))

    def test_lifetime(self):
        doc = read(HERE/'lifetime.json')
        acceptance.same_build(read(HERE/'scale.json'),doc)
        self.assertEqual(doc['fixture'],sha(lifetime.fixture().encode()))
        self.assertFalse(doc['baseline'] or doc['linear'])
        for host in parity.HOSTS:
            for case in ('fixed','grow'):
                s = acceptance.summarize(doc[host][case])
                self.assertEqual(s['outstanding'],0)
                self.assertEqual(s['weak'][1::2],[0,0])
                self.assertEqual(s['weak'][0],54)
                self.assertGreater(s['weak'][2],0)
                self.assertEqual((s['attempts'],s['aliasHits']),(32,112))

    def test_peak_comparisons(self):
        control = read(ROOT/'reports/memory/dplus/types.json')['A']
        builds = {'A':control,'old':read(BEFORE/'scale.json'),'D+':read(HERE/'scale.json')}
        for filename,n in (('peaks',1000),('repeat',1000),('small',50)):
            doc = read(HERE/(filename+'.json'))
            self.assertEqual(doc.get('touch',1000),n)
            self.assertEqual(doc['flags'],scale_peak.FLAGS)
            self.assertEqual(len({r['device'] for runs in doc['samples'].values() for r in runs}),1)
            for g,expected in builds.items():
                for key in ('assembly','plugin','sources','probe'):
                    self.assertEqual(doc['builds'][g][key],expected[key])
                self.assertEqual(len(doc['samples'][g]),3)
            if n==1000:
                for metric in ('peakWorking','peakCommit'):
                    def peak(group):
                        return median(r[metric] for r in doc['samples'][group])
                    self.assertLess(peak('D+'),peak('old'))

    def test_process_and_gc(self):
        prior,doc = (read(p/'process.json') for p in (BEFORE,HERE))
        acceptance.same_build(read(HERE/'scale.json'),doc['builds']['D+'])
        self.assertEqual(doc['builds']['A'],prior['builds']['A'])
        for k in ('flags','fixtures'):
            self.assertEqual(doc[k],prior[k])
        for g in ('A','D+'):
            self.assertEqual(len(doc['samples'][g]),3)
            for run in doc['samples'][g]:
                self.assertTrue(run['device'].startswith('XZDEVICE|Direct3D11|'))
                for key in ('mixed','resident','large'):
                    self.assertEqual(run['loads'][key]['gc']==0,g=='D+')
        for col in (4,5):
            def peak(group):
                return median(row['loads']['large']['post'][col] for row in doc['samples'][group])
            self.assertLess(peak('D+'),0.8*peak('A'))
