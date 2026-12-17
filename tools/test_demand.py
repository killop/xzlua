"""Verify release provenance and the contract of the shared type registry."""
import csv
import math
import unittest
from statistics import median

import acceptance
import binding_bench
import parity
import registration
import retention
import scale_bench
import sources
import upm
import upstream
from freeze import ROOT, sha

HERE = ROOT/'reports/demand'
PREVIOUS = ROOT/'reports/shared'


def data(name,folder=HERE):
    return acceptance.read(folder/(name+'.json'))


def retained(rows,phase):
    return median(r[phase]['managed'] - r['empty']['managed'] for r in rows)


class RegistryEvidence(unittest.TestCase):
    def test_release(self):
        builds = data('builds')
        self.assertEqual(acceptance.current_build()['native']['inputs'],acceptance.ledger_native_inputs())
        self.assertEqual(sha((HERE/'builds.json').read_bytes()),
                         acceptance.read(ROOT/'reports/native/builds.json')['previousBuilds'])
        self.assertEqual(builds['previousBuilds'],sha((PREVIOUS/'builds.json').read_bytes()))
        stamp = acceptance.source_stamps('demand/builds.json')
        for g,engine in parity.CANDIDATES.items():
            record = builds['profiles'][g]
            self.assertTrue(record['version'].startswith('0.2.9-'))
            if engine:
                self.assertEqual(record['plugin'],builds['native']['dlls'][engine])
            else:
                self.assertEqual(record['plugin'],data('builds',PREVIOUS)['profiles'][g]['plugin'])
            for path,digest in record['changes'].items():
                self.assertEqual(stamp[g][path],digest)
            acceptance.same_build(record,data('parity')['profiles'][g],data('scale60')['builds'][g])
        self.assertEqual(builds['protocol'],upm.PROTOCOL)

    def test_upstream_projection(self):
        proof = data('upstream')
        self.assertEqual(proof['status'],'reconstructed')
        self.assertEqual(proof['candidate'],upstream.ZLUA)
        self.assertEqual(proof['lockDigest'],sha(upstream.ZLOCK.read_bytes()))
        self.assertEqual(set(proof['bindingInputs']),set(upstream.ZBINDINGS))
        stamps = acceptance.source_stamps('demand/builds.json')
        for key,entry in proof['bindingInputs'].items():
            self.assertEqual(entry['old'],entry['candidate'])
            for g in parity.CANDIDATES:
                self.assertEqual(stamps[g]['XLua/Src/XZLua/'+key],entry['candidate'])

    def test_type_registration(self):
        contract = data('parity')
        previous = data('parity',PREVIOUS)
        self.assertEqual(contract['differences'],[])
        self.assertEqual((contract['cases'],contract['hosts']),(809,8))
        self.assertEqual(contract['fixtures'],previous['fixtures'])
        for g in parity.CANDIDATES:
            for host in parity.HOSTS:
                a,b = (doc['profiles'][g][host] for doc in (contract,previous))
                self.assertEqual(a['observations'],b['observations'])
                self.assertEqual(a['storageEnvironments'],2)
        names = data('registration')
        acceptance.same_build(data('builds')['profiles']['D+'],names['D+'])
        self.assertEqual(names['A']['plugin'],data('ops')['A']['build']['plugin'])
        for g in ('A','D+'):
            self.assertEqual(names[g]['probe'],sha(registration.PROBE.read_bytes()))
            for host in parity.HOSTS:
                self.assertEqual(names[g][host],names['A']['editor'])
                self.assertEqual(names[g][host],'registration-ok|12|20')

    def test_residency(self):
        new,old = data('after'),data('after',PREVIOUS)
        sizes,compared = data('sizes'),data('comparison')
        baseline = data('comparison',PREVIOUS)
        acceptance.same_build(data('builds')['profiles']['D+'],new,data('scale'),compared['builds']['D+'])
        self.assertEqual(new['probe'],sha((retention.FIXTURES/'XZLua.cs.txt').read_bytes()))
        self.assertEqual((new['types'],new['probe']),(old['types'],old['probe']))
        self.assertEqual(len(new['normal']),3)
        for phase in ('registered','temporary','many','settled'):
            self.assertLess(retained(new['normal'],phase),retained(old['normal'],phase))
        self.assertEqual(compared['flags'],baseline['flags'])
        self.assertEqual(len({v['declarations'] for v in compared['builds'].values()}),1)
        for g in ('A','Z','D+'):
            self.assertEqual(compared['builds'][g]['assembly'],sizes[g]['assembly'])
            self.assertEqual(len(compared['runs']['1000'][g]),3)
        self.assertEqual(sizes['0.2.8'],data('sizes',PREVIOUS)['D+'])
        self.assertLess(sizes['D+']['player'],sizes['0.2.8']['player'])
        values = [retained([r['stages'] for r in doc['runs']['1000']['D+']],'repeat')
                  for doc in (compared,baseline)]
        self.assertLess(values[0],values[1])

    def test_ownership(self):
        stamp = data('builds')['profiles']['D+']
        life = data('lifetime-D+')
        acceptance.same_build(stamp,life)
        for host,name in [('player','audit-D+'),('editor','editor-D+')]:
            doc = data(name)
            acceptance.same_build(stamp,doc)
            for mode in ('fixed','grow'):
                row = life[host][mode]
                self.assertEqual(len(row['released']),18)
                self.assertEqual(row['weak'][3],0)
                audit = doc[host][mode]['audit']
                post = audit['post2']
                self.assertGreater(post['frame'],audit['inline']['frame'])
                self.assertEqual((post['plans'],post['owners']),(0,[]))

    def test_benchmark(self):
        doc,batches = data('scale60'),data('batches')
        self.assertEqual(doc['runs'],3)
        self.assertEqual({k:sha(v.encode()) for k,v in scale_bench.fixture().items()},
                         data('collector',PREVIOUS)['fixture'])
        with (HERE/'Scale60.csv').open(encoding='utf-8-sig',newline='') as stream:
            speeds = list(csv.reader(stream))[1:]
        with (HERE/'GC60.csv').open(encoding='utf-8-sig',newline='') as stream:
            counts = list(csv.reader(stream))[1:]
        self.assertEqual(len(speeds),120)
        self.assertEqual(len(counts),120)
        for host in parity.HOSTS:
            for i,g in enumerate(('A',*parity.CANDIDATES)):
                row = doc[host][g]
                raw = batches[host][g]
                self.assertEqual(len(raw),3)
                for run in raw:
                    self.assertEqual(len(run),60)
                    self.assertTrue(all(len(v)==5 and min(v)>=0 for v in run))
                self.assertEqual(row['gc'],[max(map(max,col)) for col in zip(*raw)])
                ratio = [a/b for a,b in zip(doc[host]['A']['ns'],row['ns'])]
                self.assertEqual(len(ratio),60)
                self.assertEqual(row['speed'],ratio)
                self.assertAlmostEqual(row['mean'],math.exp(sum(map(math.log,ratio))/60))
                self.assertEqual([r[3+i] for r in speeds if r[2]==host],[f'{v:.3f}×' for v in ratio])
                self.assertEqual([int(r[4+i]) for r in counts if r[2]==host],row['gc'])

    def test_common_operations(self):
        proof = data('ops')
        old = data('ops',PREVIOUS)
        for key in ('A','Z','0.2.7','0.2.8'):
            self.assertEqual(proof[key]['build'],old['D+' if key=='0.2.8' else key]['build'])
        acceptance.same_build(data('builds')['profiles']['D+'],proof['D+']['build'])
        for host,n in [('player',10),('editor',5)]:
            self.assertEqual(len(proof['D+'][host]),n)
            self.assertEqual(len(binding_bench.comparison(proof)[host]['D+']),11)
