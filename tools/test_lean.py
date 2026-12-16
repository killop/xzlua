"""0.2.7 measurements must describe one package set on all hosts."""
import math
import unittest

import acceptance
import binding_bench
import editor_owners
import lifetime
import parity
from freeze import ROOT, sha

HERE=ROOT/'reports/lean'
PREVIOUS=ROOT/'reports/direct'
GROUPS=tuple(parity.CANDIDATES)


def read(name):
    return acceptance.read(HERE/name)


class ResourceTests(unittest.TestCase):
    def test_build_identity(self):
        doc=read('builds.json')
        self.assertEqual(sha((HERE/'builds.json').read_bytes()),acceptance.read(ROOT/'reports/shared/builds.json')['previousBuilds'])
        self.assertEqual(doc['previousBuilds'],sha((PREVIOUS/'builds.json').read_bytes()))
        self.assertEqual(set(doc['profiles']),set(GROUPS))
        stamps=acceptance.source_stamps('lean/builds.json')
        current=acceptance.source_stamps()
        for g,engine in parity.CANDIDATES.items():
            with self.subTest(g=g):
                record=doc['profiles'][g]
                self.assertTrue(record['version'].startswith('0.2.7-'))
                if engine:
                    self.assertEqual(record['plugin'],doc['native']['dlls'][engine])
                    self.assertEqual(current[g]['XLua/Src/XZLua/Layout.cs'],sha((ROOT/'native/Layout.cs').read_bytes()))
                else:
                    self.assertEqual(record['plugin'],acceptance.read(PREVIOUS/'builds.json')['profiles'][g]['plugin'])
                for key,value in record['changes'].items():
                    self.assertEqual(stamps[g][key],value)
                for name in ('CallbackSlots','SignatureCalls','Binding','ShortText','Accessors','Editor/SignatureGenerator'):
                    self.assertEqual(current[g]['XLua/Src/XZLua/'+name+'.cs'],sha((ROOT/'runtime'/(name+'.cs')).read_bytes()))

    def test_constructor_and_action_semantics(self):
        doc=read('parity.json')
        old=acceptance.read(PREVIOUS/'parity.json')
        self.assertEqual((doc['cases'],doc['hosts'],doc['schema'],doc['differences']),(809,8,parity.SCHEMA,[]))
        self.assertEqual(doc['fixtures'],{name:sha(src.read_bytes()) for name,src in parity.ACTION_FILES.items()})
        for g in GROUPS:
            row=doc['profiles'][g]
            acceptance.same_build(read('builds.json')['profiles'][g],row)
            for host in parity.HOSTS:
                counters=row[host]
                self.assertEqual((counters['actionEnvironments'],counters['routeEnvironments'],counters['reusedInputs']),(2,2,32))
                self.assertEqual(counters['observations'],old['profiles'][g][host]['observations'])

    def assert_closed(self,item):
        self.assertEqual(len(item['released']),18)
        self.assertTrue(all(row[-1]==0 for row in item['released']))
        total,live,plans,remaining=item['weak']
        self.assertEqual((total,plans,remaining),(54,326,0))
        return live

    def assert_post_close(self,item):
        live=self.assert_closed(item)
        audit=item['audit']
        self.assertEqual(list(audit),['inline','post1','post2'])
        self.assertEqual(live,len(audit['inline']['owners']))
        self.assertGreater(audit['post2']['frame'],audit['inline']['frame'])
        for snapshot in audit.values():
            self.assertEqual(snapshot['plans'],0)
        self.assertEqual(audit['post2']['owners'],[])

    def test_lifetime(self):
        for g in GROUPS:
            doc=read('lifetime-'+g+'.json')
            audit=read('owners-'+g+'.json')
            editor=read('editor-owners-'+g+'.json')
            acceptance.same_build(read('builds.json')['profiles'][g],doc,audit,editor)
            self.assertEqual(editor['fixture'],sha(editor_owners.fixture().encode()))
            self.assertEqual(doc['fixture'],sha(lifetime.fixture().encode()))
            self.assertEqual(audit['fixture'],sha(lifetime.fixture(True).encode()))
            for mode in ('fixed','grow'):
                self.assertEqual(self.assert_closed(doc['editor'][mode]),0)
                synchronous=audit['editor'][mode]
                self.assertLessEqual(self.assert_closed(synchronous),synchronous['closed'][-1][4])
                self.assert_post_close(editor['editor'][mode])
                # The synchronous Player measurement runs on the startup
                # stack. Check the pair and each later cycle separately.
                inline=doc['player'][mode]
                live=self.assert_closed(inline)
                self.assertTrue(all(row[4]==0 for row in inline['closed'][1:]))
                self.assertLessEqual(live,inline['closed'][0][4])
                if live != 0:
                    # Preserve the synchronous anomaly in the published data.
                    # Require an additional same-binary replay and an audit.
                    self.assertEqual(live,1)
                    self.assertEqual(read('replay-'+g+'.json')['assembly'],doc['assembly'])
                self.assert_post_close(audit['player'][mode])

    def test_owner_replays(self):
        for replay,source in [('replay-D+.json','lifetime-D+.json'),('ownership.json','owners-D+.json')]:
            raw=read(replay)
            base=read(source)
            acceptance.same_build(base,raw)
            for k in ('fixture','assembly'):
                self.assertEqual(raw[k],base[k])
            for mode in ('fixed','grow'):
                if replay=='replay-D+.json':
                    self.assertEqual(len(raw[mode]),3)
                    for run in raw[mode]:
                        self.assertEqual(run['closed'][1:],[0]*16)
                        self.assertLessEqual(self.assert_closed(run),run['closed'][0])
                else:
                    self.assertEqual(len(raw[mode]),8)
                    for run in raw[mode]:
                        self.assert_post_close(run)

    def test_codegen_and_memory(self):
        sizes=read('sizes.json')
        old=acceptance.read(PREVIOUS/'resources/scale.json')
        self.assertEqual(sizes['types1000']['D+ 0.2.6']['assembly'],old['assembly'])
        comparison=read('comparison.json')
        for g in GROUPS:
            with self.subTest(profile=g):
                scale=read('scale.json' if g=='D+' else 'scale-'+g+'.json')
                acceptance.same_build(read('builds.json')['profiles'][g],scale)
                self.assertEqual((scale['types'],scale['owners'],scale['factories']),(1000,1000,1))
                item=sizes['types1000'][g]
                self.assertEqual(item['assembly'],scale['assembly'])
                self.assertEqual(item['csBytes']+item['linkXml'],scale['generatedBytes'])
                self.assertEqual(scale['sources'],old['sources'])
                self.assertEqual(scale['probe'],old['probe'])
                if g=='D+':
                    runs={key:value[g] for key,value in comparison['runs'].items()}
                    build=comparison['builds'][g]
                else:
                    probe=read('graphics-'+g+'.json')
                    self.assertEqual(probe['flags'],comparison['flags'])
                    runs,build=probe['runs'],probe['build']
                self.assertEqual(build['assembly'],item['assembly'])
                self.assertEqual(set(runs),{'0','50','1000'})
                for group in runs.values():
                    self.assertEqual(len(group),3)
                    self.assertTrue(all(row['peakWorking']>0 and row['peakCommit']>0 for row in group))
        self.assertLess(sizes['types1000']['D+']['player'],sizes['types1000']['D+ 0.2.6']['player'])
        self.assertLess(sizes['types1000']['D+']['csBytes'],sizes['types1000']['D+ 0.2.6']['csBytes'])
        self.assertLess(read('scale.json')['aot']['GenericInstTable'],old['aot']['GenericInstTable'])

    def test_mixed_process(self):
        data=read('process.json')
        old=acceptance.read(PREVIOUS/'resources/process.json')
        self.assertEqual(data['fixtures'],old['fixtures'])
        self.assertEqual(data['flags'],old['flags'])
        self.assertEqual(data['builds']['A'],old['builds']['A'])
        acceptance.same_build(read('builds.json')['profiles']['D+'],data['builds']['D+'])
        extra=read('process-extra.json')
        for key in ('flags','fixtures'):
            self.assertEqual(extra[key],data[key])
        self.assertEqual(set(extra['samples']),{'D','E1','E2'})
        device=data['samples']['A'][0]['device']
        for g in extra['samples']:
            acceptance.same_build(read('builds.json')['profiles'][g],extra['builds'][g])
        data['samples'].update(extra['samples'])
        for g in ('A',*GROUPS):
            self.assertEqual(len(data['samples'][g]),3)
            self.assertTrue(all(item['device']==device for item in data['samples'][g]))
            for row in data['samples'][g]:
                self.assertEqual(set(row['loads']),{'mixed','resident','large'})
                for key,load in row['loads'].items():
                    self.assertGreaterEqual(load['allocated'],0)
                    self.assertGreaterEqual(load['gc'],0)
                    self.assertGreaterEqual(load['peak'][4],load['peak'][3])
                    if g=='D+':
                        self.assertEqual(load['gc'],0)

    def test_same_binaries_and_rates(self):
        ops=read('ops.json')
        data=read('scale60.json')
        for g in GROUPS:
            acceptance.same_build(read('builds.json')['profiles'][g],data['builds'][g],ops[g]['build'])
            self.assertEqual(data['builds'][g]['assembly'],read('sizes.json')['suite60'][g]['assembly'])
        for host in parity.HOSTS:
            for g in ('A',*GROUPS):
                v=data[host][g]
                self.assertEqual(len(v['gc']),60)
                self.assertEqual(len(v['speed']),60)
                self.assertTrue(all(x>=0 for x in v['gc']))
                self.assertTrue(all(math.isfinite(x) and x>0 for x in v['ns']))
                for i,speed in enumerate(v['speed']):
                    self.assertAlmostEqual(speed,data[host]['A']['ns'][i]/v['ns'][i])
                if host=='player' and g in ('D+','E1','E2'):
                    self.assertGreaterEqual(min(v['speed']),1)
        self.assertEqual(ops['Z']['build'],acceptance.read(PREVIOUS/'ops.json')['Z']['build'])
        binding_bench.require_zlua(ops,['D+','E1','E2'])

    def test_direct_allocation_controls(self):
        import binding_allocations as alloc
        import upstream
        data=read('allocations.json')
        self.assertEqual(data['fixtures'], {k:sha(s.encode()) for k,s in alloc.fixture().items()})
        self.assertEqual(data['builds']['Z']['commit'], upstream.ZLUA)
        self.assertEqual(set(data['samples']), set(alloc.GROUPS))
        for g in alloc.GROUPS:
            if g in GROUPS:
                acceptance.same_build(read('builds.json')['profiles'][g], data['builds'][g])
            samples=data['samples'][g]
            self.assertEqual(len(samples),3)
            for run in samples:
                empty, positive=run['control']
                self.assertGreaterEqual(positive, 1024)
                self.assertLess(empty, positive)
                self.assertEqual(list(run['rows']), binding_bench.NAMES)
                for row in run['rows'].values():
                    self.assertEqual(list(map(int,row)),list(alloc.STEPS))
                    for window in row.values():
                        self.assertEqual(set(window),{'bytes','gc'})
                        for values in window.values():
                            self.assertEqual(len(values),5)
                            self.assertGreaterEqual(min(values),0)

    def test_binary_sections(self):
        sizes=read('sizes.json')
        for suite in sizes.values():
            for g,item in suite.items():
                parts=item['sections']
                self.assertGreater(parts['assembly']['il2cpp'],0)
                self.assertEqual(parts['assembly']['.text'],item['gameText'])
                if g!='Z':
                    self.assertEqual(parts['plugin']['.text'],item['pluginText'])
                self.assertEqual(sum(sum(v.values()) for v in parts.values()),item['codeBytes'])
                self.assertLess(item['codeBytes'],item['player'])
        large=sizes['types1000']
        self.assertLess(large['D+']['codeBytes'],large['D+ 0.2.6']['codeBytes'])
        self.assertLess(large['D+']['metadata'],large['D+ 0.2.6']['metadata'])
        self.assertLess(large['D+']['gameAssembly'],large['D+ 0.2.6']['gameAssembly'])

    def test_gc_maxima(self):
        raw=read('batches.json')
        stats=read('scale60.json')
        for host in parity.HOSTS:
            for g in ('A',*GROUPS):
                batches=raw[host][g]
                self.assertEqual(len(batches),stats['runs'])
                for row in batches:
                    self.assertEqual(len(row),60)
                    self.assertTrue(all(len(v)==5 and min(v)>=0 for v in row))
                maxima=[max(map(max,col)) for col in zip(*batches)]
                self.assertEqual(maxima,stats[host][g]['gc'])
                if host=='player' and g in ('D+','E1','E2'):
                    self.assertEqual(maxima[46],0,'128 rotating strings')
