"""Release evidence for paged roots, declaration binding and pressure recovery."""
import json
import shutil
import unittest
from pathlib import Path
from statistics import median
from unittest.mock import patch

import acceptance
import binding_bench
import parity
import retention
import scale_bench
import sources
import sync
import upstream
from workdirs import scratch
from freeze import ROOT, sha

HERE = ROOT/'reports/shared'


def read(name):
    return acceptance.read(HERE/name)


def resident(samples, stage):
    return median(r[stage]['managed']-r['empty']['managed'] for r in samples)


class SharedStorageTests(unittest.TestCase):
    def test_locked_slot_registry(self):
        upstream.verify_zlua()
        source = (upstream.UPSTREAM_ZLUA/upstream.ZOBJECTS).read_text('utf-8-sig')
        projected = upstream.object_slots(source)
        self.assertNotIn('s_objectCacheRef',projected)
        self.assertNotIn('LuaDll.',projected)
        body = source[source.index('        private sealed class ObjectSlotRegistry'):
                      source.index('        internal static void Initialize(IntPtr L)')]
        self.assertIn(body,projected.replace('sealed partial class','sealed class'))
        with self.assertRaises(ValueError):
            upstream.object_slots(source.replace('void Initialize(IntPtr L)','void Initialize()'))
        stamps = acceptance.source_stamps()
        for group in parity.CANDIDATES:
            self.assertEqual(stamps[group]['XLua/Src/XZLua/'+upstream.ZOBJECTS],sha(projected.encode()))
            for source in ('ObjectStorage.cs','LuaGcPacing.cs'):
                self.assertEqual(stamps[group]['XLua/Src/XZLua/'+source],
                                 sha((ROOT/'runtime'/source).read_bytes()))

    def test_release_chain(self):
        builds = read('builds.json')
        inputs = acceptance.read(ROOT/'reports/demand/native-inputs.v8.json')
        self.assertEqual(builds['native']['inputs'],sha(json.dumps(inputs,sort_keys=True,separators=(',',':')).encode()))
        self.assertEqual(acceptance.current_build()['native']['inputs'],acceptance.ledger_native_inputs())
        self.assertEqual(builds['previousBuilds'],sha((ROOT/'reports/lean/builds.json').read_bytes()))
        for g,engine in parity.CANDIDATES.items():
            record = builds['profiles'][g]
            self.assertTrue(record['version'].startswith('0.2.8-'))
            if engine:
                self.assertEqual(record['plugin'],builds['native']['dlls'][engine])
            else:
                self.assertEqual(record['plugin'],sha((upstream.VENDOR/'Assets/Plugins/x86_64/xlua.dll').read_bytes()))
            self.assertEqual(record['package'],read('parity.json')['profiles'][g]['package'])

    def test_all_hosts(self):
        doc=read('parity.json')
        previous=acceptance.read(ROOT/'reports/lean/parity.json')
        self.assertEqual((doc['cases'],doc['hosts'],doc['schema'],doc['differences']),(809,8,parity.SCHEMA,[]))
        self.assertEqual(doc['fixtures'],{k:sha(v.read_bytes()) for k,v in parity.FILES.items()})
        for g in parity.CANDIDATES:
            row = doc['profiles'][g]
            acceptance.same_build(read('builds.json')['profiles'][g],row)
            for host in parity.HOSTS:
                self.assertEqual(row[host]['storageEnvironments'],2)
                self.assertEqual(row[host]['observations'],previous['profiles'][g][host]['observations'])

    def test_pressure_recovery(self):
        old,new,z = (read(k+'.json') for k in ('before','after','zlua'))
        self.assertEqual(z['commit'],upstream.ZLUA)
        prior=acceptance.read(ROOT/'reports/lean/builds.json')['profiles']['D+']
        acceptance.same_build(prior,old)
        acceptance.same_build(read('builds.json')['profiles']['D+'],new,read('scale.json'))
        self.assertEqual(old['probe'],new['probe'])
        self.assertEqual(old['types'],new['types'])
        self.assertEqual(new['types'],read('scale.json')['sources'])
        for source,doc,key in [('ZLua',z,'runs'),('XZLua',old,'normal'),('XZLua',new,'normal')]:
            self.assertEqual(doc['probe'],sha((retention.FIXTURES/(source+'.cs.txt')).read_bytes()))
            self.assertEqual(len(doc[key]),3)
            for row in doc[key]:
                for phase in ('registered','temporary','retained','released','many','releasedMany','settled'):
                    self.assertEqual(row[phase]['types'],1000)
                self.assertGreater(row['many']['managed'],row['released']['managed'])
        for stage in ('registered','temporary','many','settled'):
            self.assertLess(resident(new['normal'],stage),resident(old['normal'],stage))
        self.assertLessEqual(resident(new['normal'],'settled'),resident(new['normal'],'released'))
        self.assertEqual(resident(z['runs'],'settled'),0)
        self.assertGreater(resident(z['runs'],'managed4'),0)

    def test_separate_memory_counters(self):
        data=read('comparison.json')
        self.assertEqual(len({r['declarations'] for r in data['builds'].values()}),1)
        self.assertEqual(data['builds']['Z']['commit'],upstream.ZLUA)
        acceptance.same_build(read('builds.json')['profiles']['D+'],data['builds']['D+'])
        sizes=read('sizes.json')
        for group in ('A','Z','D+'):
            self.assertEqual(data['builds'][group]['assembly'],sizes[group]['assembly'])
            self.assertEqual(sizes[group]['codeBytes'],sum(sum(s.values()) for s in sizes[group]['sections'].values()))
            for n in ('0','50','1000'):
                self.assertEqual(len(data['runs'][n][group]),3)
        rows=data['runs']['1000']
        self.assertEqual(resident([r['stages'] for r in rows['Z']],'repeat'),0)
        self.assertGreater(resident([r['stages'] for r in rows['D+']],'repeat'),0)

    def test_benchmark(self):
        self.assertEqual(sha((ROOT/'tools/scale_bench.py').read_bytes()),read('collector.json')['sha256'])
        self.assertEqual({k:sha(v.encode()) for k,v in scale_bench.fixture().items()},read('collector.json')['fixture'])
        doc = read('scale60.json')
        batches = read('batches.json')
        self.assertEqual(doc['runs'],3)
        for g in parity.CANDIDATES:
            acceptance.same_build(read('builds.json')['profiles'][g],doc['builds'][g])
            for host in parity.HOSTS:
                row=doc[host][g]
                self.assertEqual([len(row[k]) for k in ('gc','speed','ns')],[60]*3)
                runs=batches[host][g]
                self.assertEqual(len(runs),doc['runs'])
                for run in runs:
                    self.assertEqual(len(run),60)
                    self.assertTrue(all(len(v)==5 and min(v)>=0 for v in run))
                self.assertEqual([max(map(max,col)) for col in zip(*runs)],row['gc'])
                for i,speed in enumerate(row['speed']):
                    self.assertAlmostEqual(speed,doc[host]['A']['ns'][i]/row['ns'][i])

    def test_projection_replay(self):
        doc = read('upstream.json')
        self.assertEqual(doc['status'],'reconstructed')
        self.assertEqual(doc['lockDigest'],sha(upstream.ZLOCK.read_bytes()))
        self.assertEqual(doc['locked'],upstream.ZLUA)
        self.assertEqual(doc['candidate'],upstream.ZLUA)
        self.assertEqual(set(doc['bindingInputs']),set(upstream.ZBINDINGS))
        for path,row in doc['bindingInputs'].items():
            digest = sha(upstream.binding_bytes(upstream.UPSTREAM_ZLUA,path))
            self.assertEqual((row['old'],row['candidate']),(digest,digest))

    def test_shutdown_and_ownership(self):
        stamp = read('builds.json')['profiles']['D+']
        shutdown = read('shutdown.json')
        self.assertEqual(shutdown['0.2.8']['package'],stamp['package'])
        previous = acceptance.read(ROOT/'reports/lean/builds.json')['profiles']['D+']
        self.assertEqual(shutdown['0.2.7']['package'],previous['package'])
        for version in ('0.2.7','0.2.8'):
            group = shutdown[version]
            self.assertEqual(group['fixture'],shutdown['0.2.8']['fixture'])
            rows = group['samples']
            self.assertEqual(sorted((r['mode'],r['i']) for r in rows),
                             [(mode,i) for mode in ('fixed','grow') for i in range(4)])
            for row in rows:
                self.assertNotIn('error',row)
                self.assertEqual(row['released'],18)
                self.assertEqual(row['weak'][3],0)
        life,player,editor = (read(name+'-D+.json') for name in ('lifetime','audit','editor'))
        acceptance.same_build(stamp,life,player,editor)
        for host,doc in [('editor',editor),('player',player)]:
            for mode in ('fixed','grow'):
                self.assertEqual(len(life[host][mode]['released']),18)
                audit = doc[host][mode]['audit']
                post = audit['post2']
                self.assertGreater(post['frame'],audit['inline']['frame'])
                self.assertEqual((post['plans'],post['owners']),(0,[]))

    def test_upgrade_review(self):
        # Simulate upstream changes without requiring a second git checkout.
        path = upstream.ZOBJECTS
        def candidate(repo,commit,paths,folder):
            shutil.copytree(upstream.UPSTREAM_ZLUA,folder)
            src = folder/path
            payload = src.read_bytes()
            self.assertIn(before,payload)
            src.write_bytes(payload.replace(before,after,1))
            return upstream.manifest(folder)

        with scratch() as base, patch.object(sync,'revision',return_value='a'*40), \
                patch.object(sync,'export',side_effect=candidate):
            for label,before,after in [('host',b'void Initialize(IntPtr L)',b'void Initialize(IntPtr L) '),
                                       ('slots',b'InitialCapacity = 1024',b'InitialCapacity = 512')]:
                stage = Path(base)/label
                doc = sync.run(stage,None,'candidate',kind='zlua')
                self.assertEqual(doc['status'],'review')
                self.assertTrue((stage/'diff'/(path+'.diff')).is_file())
                self.assertEqual((stage/'binding-diff'/(path+'.diff')).is_file(),label=='slots')
            before,after = b'void Initialize(IntPtr L)',b'void Initialize()'
            stage = Path(base)/'moved'
            with self.assertRaisesRegex(ValueError,'registry boundary'):
                sync.run(stage,None,'candidate',kind='zlua')
            self.assertEqual(acceptance.read(stage/'review.json')['status'],'blocked')

    def test_common_calls(self):
        proof = read('ops.json')
        prior = acceptance.read(ROOT/'reports/lean/ops.json')
        for key in ('A','Z','0.2.7'):
            self.assertEqual(proof[key]['build'],prior['D+' if key=='0.2.7' else key]['build'])
        acceptance.same_build(read('builds.json')['profiles']['D+'],proof['D+']['build'])
        self.assertEqual(proof['Z']['build']['commit'],upstream.ZLUA)
        for host,count in [('player',5),('editor',3)]:
            self.assertEqual(len(proof['D+'][host]),count)
            self.assertEqual(len(binding_bench.comparison(proof)[host]['D+']),11)
