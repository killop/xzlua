"""The current candidate is verified separately from the last full release."""
import csv
import unittest

import acceptance
import binding_report
import parity
import upstream
import upm
from freeze import ROOT, sha
from matrix import CANDIDATES

REPORTS=ROOT/'reports/binding'


class BindingCandidate(unittest.TestCase):
    def test_implementations(self):
        upstream.verify_zlua()
        doc=acceptance.read(REPORTS/'builds.json')
        self.assertEqual(doc['protocol'],upm.PROTOCOL)
        self.assertIn('ProtocolVersion = '+str(upm.PROTOCOL)+';', (ROOT/'runtime/BindingModule.cs').read_text('utf8'))
        self.assertEqual(doc['zluaLock'],sha((ROOT/'reports/shared/zlua.v7.json').read_bytes()))
        locked=acceptance.read(ROOT/'reports/shared/zlua.v7.json')
        now=acceptance.read(upstream.ZLOCK)
        self.assertEqual(locked['commit'],now['commit'])
        self.assertEqual(locked['files'],{k:v for k,v in now['files'].items()
                                          if k not in (upstream.ZOBJECTS,upstream.ZOBJECTS+'.meta')})
        params=upstream.params_declaration((upstream.UPSTREAM_ZLUA/upstream.ZPARAMS).read_text('utf8'))
        self.assertIn('public static bool IsParamsParameter(',params)
        self.assertNotIn('LooksLikeArrayUserDataArg',params)
        with self.assertRaises(ValueError):
            upstream.params_declaration(params)
        for g in CANDIDATES:
            stamp=doc['profiles'][g]['changes']
            for key in (upstream.ZPARAMS,upstream.ZEXTENSION):
                expected=params.encode() if key==upstream.ZPARAMS else (upstream.UPSTREAM_ZLUA/key).read_bytes()
                self.assertEqual(stamp['XLua/Src/XZLua/'+key],sha(expected))

    def test_candidate_identity(self):
        stamps=acceptance.read(REPORTS/'builds.json')['profiles']
        current=acceptance.read(REPORTS/'parity.json')
        control=acceptance.read(REPORTS/'linear.json')
        self.assertEqual(current['fixtures'],{k:sha(p.read_bytes()) for k,p in parity.PREVIOUS_FILES.items()})
        acceptance.verify_control(current,control)
        previous=acceptance.read(ROOT/'reports/parity.json')
        self.assertEqual(previous['schema'],current['schema'])
        for g in CANDIDATES:
            for h in parity.HOSTS:
                self.assertEqual(previous['profiles'][g][h]['observations'],
                                 current['profiles'][g][h]['observations'])
        timings=acceptance.read(REPORTS/'scale60.json')
        ops=acceptance.read(REPORTS/'ops.json')
        for g in CANDIDATES:
            acceptance.same_build(stamps[g],current['profiles'][g],timings['builds'][g])
            if g in ops:
                acceptance.same_build(stamps[g],ops[g]['build'])
        with (REPORTS/'GC60.csv').open(encoding='utf-8-sig',newline='') as stream:
            self.assertEqual(list(csv.reader(stream))[1:],
                             [[str(v) for v in r] for r in binding_report.gc_rows(timings)])
        with (REPORTS/'Operations.csv').open(encoding='utf-8-sig',newline='') as stream:
            self.assertEqual(list(csv.reader(stream))[1:],list(binding_report.compare(ops)))

    def test_scale(self):
        prior=acceptance.read(ROOT/'reports/scale-upm.json')
        now=acceptance.read(REPORTS/'scale.json')
        package=acceptance.read(REPORTS/'builds.json')['profiles']['E2']
        for name,count in [('A1000',1),('B1000',9)]:
            entry=now[name]
            acceptance.same_build(package,entry)
            for key in ('sources','probe','types','mixed'):
                self.assertEqual(entry[key],prior[name+'/E2'][key])
            self.assertEqual(entry['factories'],count)
            self.assertEqual(entry['aot']['objectFloatDefinitions'],1)
            for h in parity.HOSTS:
                for n in (0,50,1000):
                    sample=entry[h][str(n)]
                    self.assertGreaterEqual(sample['runs'],2)
                    self.assertEqual(sample['empty']['fields'],[0,0])
                    if n:
                        self.assertEqual(sample['repeat']['fields'],[n,n])
                        self.assertEqual(sample['repeat']['events'],[0,0])
                        self.assertEqual(sample['reopen']['fields'],[n+1,n+1])
        self.assertEqual(now['Z1000']['commit'],upstream.ZLUA)

    def test_official(self):
        import interop
        summary=acceptance.read(REPORTS/'automatic.json')
        self.assertEqual(summary['cases'],interop.CASES)
        self.assertEqual(summary['upstream'],upstream.SHA)
        stamps=acceptance.read(REPORTS/'builds.json')['profiles']
        for g in CANDIDATES:
            item=summary['profiles'][g]
            acceptance.same_build(stamps[g],item)
            for host in ('editor','play','repeat','player'):
                self.assertEqual(item[host],dict(main=273,coroutine=273))
            self.assertRegex(item['marker'],r'^XZLuaBindings_[A-F0-9]{64}$')
            self.assertTrue(all(f=='EnumWrap.cs' or not f.endswith('Wrap.cs') for f in item['generated']))

    def test_storage(self):
        with (REPORTS/'payload.csv').open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.DictReader(stream))
        self.assertEqual(len(rows),60)
        for size in (12,32,64):
            for trial in range(10):
                pair={int(r['pooled']):r for r in rows if int(r['bytes'])==size and int(r['trial'])==trial}
                self.assertEqual(pair[0]['checksum'],pair[1]['checksum'])
                self.assertEqual(int(pair[0]['checksum']),1275*512*600*size//10)
                self.assertEqual(pair[1]['live'],pair[1]['pending'])
                self.assertEqual(int(pair[1]['pending']),512)
                self.assertEqual(int(pair[1]['reservedAfterDrain']),16384)
                self.assertEqual(int(pair[0]['poolPeak']),0)
