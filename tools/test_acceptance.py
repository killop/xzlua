import copy
import unittest

import acceptance
import parity
from freeze import ROOT, sha
from matrix import CANDIDATES


class Acceptance(unittest.TestCase):
    def setUp(self):
        read=lambda key: acceptance.read(ROOT/'reports'/(key+'.json'))
        self.accepted=read('acceptance')
        self.current=read('parity')
        self.control=copy.deepcopy(self.current)
        self.control['profiles']={g:v['control'] for g,v in self.accepted['profiles'].items()}

    def test_control_and_lifetime(self):
        acceptance.verify_control(self.current,self.control)
        for g in CANDIDATES:
            entry=self.accepted['profiles'][g]
            acceptance.same_build(entry,self.current['profiles'][g])
            # Archived delegate-only fixture. The slot-aware revision has its own capture.
            self.assertEqual(entry['lifetime']['fixture'],
                             'a8adfe10006a9c108fdf7983c3d24f9aa249d5829f9bac45e411c0efaedb0289')
            for host in parity.HOSTS:
                for case in ('fixed','grow'):
                    s=entry['lifetime'][host][case]
                    self.assertEqual(s['outstanding'],0)
                    self.assertEqual((s['attempts'],s['aliasHits']),(32,112))
                    self.assertEqual(s['metadataHits']+s['analyses'],s['attempts'])
                    self.assertEqual(s['weak'][0],54)
                    self.assertGreater(s['weak'][2],0)
                    self.assertEqual(len(s['closeManaged']),17)
                    self.assertEqual(len(s['closePrivate']),17)
                    self.assertLessEqual(s['entries'],1024)
                    self.assertEqual(s['index'][:2],[1,14])
                    self.assertGreater(s['index'][2],0)
                    if g=='D':
                        self.assertEqual(s['native'],[-1]*5)
                    elif host=='player' or g=='D+':
                        self.assertEqual(s['native'][:3],[18,1,2])
                        self.assertGreaterEqual(s['native'][4],s['native'][3])
                    else:
                        self.assertEqual(s['native'],[0]*5)

    def test_changed_result_and_mixed_build(self):
        for key in ('package','plugin','content','marker','control','editor'):
            with self.subTest(key=key):
                data=copy.deepcopy(self.control)
                item=data['profiles']['D+']
                if key=='editor':
                    item[key]['observations']='other'
                else:
                    item[key]=False if key=='control' else 'other'
                with self.assertRaises(ValueError):
                    acceptance.verify_control(self.current,data)

    def test_package_update_and_delivery(self):
        import upm_check
        proof=acceptance.read(ROOT/'reports/compatibility.json')
        scripts={p.name:sha(p.read_bytes()) for p in upm_check.GAMES.glob('*.cs')}
        self.assertEqual(proof['ownership'],'ok')
        self.assertEqual(proof['reviews']['trial']['status'],'conflict')
        self.assertEqual(proof['reviews']['candidate']['status'],'packaged')
        self.assertEqual(proof['reviews']['locked']['status'],'reconstructed')
        self.assertEqual(proof['reviews']['generator']['status'],'reconstructed')
        modes=set()
        for g in CANDIDATES:
            game=proof['games'][g]
            modes.add(game['mode'])
            self.assertEqual(game['fixture'],scripts)
            acceptance.same_build(self.accepted['profiles'][g],game)
        self.assertEqual(modes,set(upm_check.MODES))
        for deliverable in ('assets','candidate'):
            for g in ('D','E2'):
                row=proof[deliverable][g]
                current=self.current['profiles'][g]
                for key in ('marker','plugin'):
                    self.assertEqual(row[key],current[key])
                for h in parity.HOSTS:
                    self.assertEqual(row[h]['observations'],current[h]['observations'])
        migration=proof['upgrade']
        base=migration['results']['migrate']
        newer=migration['results']['upgrade']
        restored=migration['results']['rollback']
        self.assertNotEqual(base['content'],newer['content'])
        acceptance.same_build(base,restored,self.accepted['profiles'][migration['profile']])
        for stage in (base,newer,restored):
            for h in parity.HOSTS:
                self.assertEqual(stage[h],dict(main=273,coroutine=273))
        self.assertEqual(base['marker'],restored['marker'])

    def test_release_scale(self):
        release=acceptance.read(ROOT/'reports/scale-release.json')
        series=acceptance.read(ROOT/'reports/scale-upm.json')
        for k,expected in (('A',1),('B',17)):
            curve=[series[f'{k}{n}/E2'] for n in (100,1000,5000,10000)]
            final=release[k+'10000/E2']
            acceptance.same_build(final,self.accepted['profiles']['E2'])
            for sample in [*curve,final]:
                self.assertEqual(sample['factories'],expected)
                self.assertEqual(sample['aot']['objectFloatDefinitions'],1)
                n=sample['types']
                for host in parity.HOSTS:
                    measured=sample[host]
                    for touched in (0,n//20,n):
                        row=measured[str(touched)]
                        self.assertGreaterEqual(row['runs'],2)
                        self.assertEqual(row['empty']['fields'],[0,0])
                        if touched:
                            self.assertEqual(row['one']['fields'],[1,1])
                            self.assertEqual(row['repeat']['fields'],[touched,touched])
                            self.assertEqual(row['repeat']['events'],[0,0])
            self.assertEqual(curve[-1]['sources'],final['sources'])
            self.assertEqual(curve[-1]['probe'],final['probe'])
