"""Offline tests for the binding scale and demand evidence."""
import json
import unittest
from pathlib import Path

import race
import report
import scale
from freeze import ROOT
from workdirs import scratch


class ScaleTests(unittest.TestCase):
    def test_same_business_code_in_control(self):
        for mixed in (False,True):
            exported=scale.fixture(100,mixed,False)
            control=scale.fixture(100,mixed,True)
            self.assertEqual(exported.split('\n',1)[1],control.split('\n',1)[1])
            self.assertEqual(exported.count('public sealed class Actor'),100)
            self.assertEqual(exported.count('public void Move0('),100)
            self.assertEqual(exported.count('public event Action Changed'),100)
            self.assertEqual(exported.count('public void Move17('),0 if mixed else 100)
            self.assertEqual(exported.count('public int Pair('),100 if mixed else 0)

    def test_scale_probe_requires_complete_host_and_workload(self):
        with scratch() as directory:
            log=Path(directory)/'test.log'
            log.with_suffix('.seconds').write_text('1.2')
            start=f'XZSCALE|{report.UNITY}|False|1000|0\n'
            rows=[f'XZSTAGE|{key}|0|123|2|3|10|0|0|0|0|0\n' for key in ('start','empty','closed','reopen')]
            def sample(items,host='player',n=0):
                log.write_text(start+''.join(items)+'XZRESULT|scale-ok\n')
                return scale.parse(log,host,n)
            scale.verify(sample(rows),0,True,False)
            for bad in [rows[:-1],rows+rows[:1],rows[::-1]]:
                with self.assertRaises(ValueError):
                    sample(bad)
            with self.assertRaises(ValueError):
                sample(rows,'editor')
            with self.assertRaises(ValueError):
                sample(rows,n=5)

    def test_eager_binding_and_stale_cache_are_detected(self):
        states={'empty':(0,0),'type':(0,0),'one':(1,0),'spread':(5,5),'repeat':(5,20005),'reopen':(6,20006)}
        stages={k:dict(fields=f,typed=t,events=0) for k,(f,t) in states.items()}
        data=dict(stages=stages,tables=[-1,-1,-1])
        scale.verify(data,5,True,False)
        for stage,key,wrong in [('one','fields',5),('type','fields',1),('spread','typed',0),
                                ('repeat','events',1),('reopen','fields',5)]:
            old=stages[stage][key]
            stages[stage][key]=wrong
            with self.assertRaises(ValueError):
                scale.verify(data,5,True,False)
            stages[stage][key]=old
        data['tables']=[10,5,0]
        with self.assertRaises(ValueError):
            scale.verify(data,5,True,False)

    def test_shared_factory_count(self):
        self.assertEqual(4,race.generated_signatures(
            ' q.Factory = Procedure<O,float>;\n q.Factory = ResultPair<O,int,int,int>;\n'
            ' q.Event = BindEvent<O,Action>(q.Method);\n q.Constructor = Create<int,int,int,V>();'))
        with self.assertRaises(ValueError):
            race.generated_signatures('Layout0<Animal>(ref q);')

    def test_contract_was_checked_with_two_environments(self):
        parity=json.loads((ROOT/'reports/parity.json').read_text('utf8'))
        self.assertEqual(parity['bindingEnvironments'],2)

    def test_reference_uses_same_workload_without_xzlua_hooks(self):
        import scale_reference
        code = scale_reference.original_probe()
        self.assertIn('LuaAppDomain.Initialize',code)
        self.assertNotIn('new LuaEnv()',code)
        self.assertNotIn('env.DoString',code)
        self.assertIn('assert(warm()==20001)',code)
        self.assertIn('LuaAppDomain.GetFunction',code)
        source, config=scale_reference.native.standard_lua()
        self.assertIn('#define LUA_IDSIZE 60',config)
        self.assertNotIn('xzlua_',config)
        self.assertNotIn(b'xzlua_', (source/'lgc.c').read_bytes())

    def test_summary_rejects_drift_and_incomplete_coverage(self):
        import scale_report
        with scratch() as directory:
            root=Path(directory)
            path=root/'scale.json'
            (root/'bin').mkdir()
            (root/'bin/GameAssembly.dll').write_bytes(b'build')
            row=dict(seconds=0.3,stages={'empty':dict(managed=5),'one':dict(managed=9)},tables=[0,0,0])
            for stage in row['stages'].values():
                stage.update(ticks=10,private=12,luaKiB=1,prepared=0,fields=0,events=0,typed=0,reflected=0)
            row.update(frequency=2000)
            runs={n:[row] for n in ['0','5','100']}
            def check():
                path.write_text(json.dumps(dict(types=100,assembly=scale_report.sha(b'build'),runs=dict(player=runs))))
                return scale_report.summarize(path)
            result=check()['player']['100']
            self.assertEqual(result['oneManagedDelta'],[4]*3)
            self.assertEqual(result['one']['ms'],[5]*3)
            runs['100'].append(row)
            with self.assertRaises(ValueError): check()
            runs.pop('100')
            with self.assertRaises(ValueError): check()
            runs['100']=[row]
            (root/'bin/GameAssembly.dll').write_bytes(b'stale')
            with self.assertRaises(ValueError): check()

    def test_published_scale_matrix(self):
        data=json.loads((ROOT/'reports/scale.json').read_text('utf8'))
        after=data['after']
        self.assertEqual(set(data['controls']),{'A','Z'})
        for layout in ('A','B'):
            series=[after[f'{layout}{n}/E2'] for n in (1000,5000,10000)]
            self.assertEqual(len({v['factories'] for v in series}),1)
            self.assertEqual(len({v['aot']['GenericMethodFunctions'] for v in series}),1)
            for v in series:
                self.assertEqual(v['aot']['objectFloatDefinitions'],1)
                self.assertEqual(v['factories'],1 if layout=='A' else 17)
                for host in ('player','editor'):
                    self.assertGreaterEqual(v[host]['0']['runs'],2)
                    self.assertEqual(v[host][str(v['types'])]['one']['fields'],[1,1])
        self.assertEqual(after['Actrl10000/E2']['factories'],0)
        for profile in ('D','D+','E1','E2'):
            item=after['A1000/'+profile]
            self.assertEqual(item['editor']['1000']['one']['fields'],[1,1])
            count=0 if profile=='D+' else 1
            self.assertEqual(item['player']['1000']['one']['fields'],[count,count])

    def test_timing_matrix_uses_accepted_packages(self):
        self.verify_matrix(ROOT/'reports','automatic.json')
        self.verify_matrix(ROOT/'reports/binding','builds.json')

    def verify_matrix(self,folder,proof):
        import csv
        import math
        speed=json.loads((folder/'scale60.json').read_text('utf8'))
        automatic=json.loads((folder/proof).read_text('utf8'))['profiles']
        parity=json.loads((folder/'parity.json').read_text('utf8'))['profiles']
        with (folder/'Scale60.csv').open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.reader(stream))[1:]
        self.assertEqual(len(rows),120)
        self.assertGreaterEqual(speed['runs'],3)
        for index,profile in enumerate(('A','D','D+','E1','E2'),start=3):
            if profile!='A':
                for name in ('package','plugin'):
                    self.assertEqual(speed['builds'][profile][name],automatic[profile][name])
                    self.assertEqual(parity[profile][name],automatic[profile][name])
            for offset,host in enumerate(('editor','player')):
                v=speed[host][profile]
                self.assertEqual(len(v['gc']),60)
                self.assertEqual(len(v['ns']),60)
                self.assertEqual(len(v['speed']),60)
                for i,row in enumerate(rows[offset::2]):
                    self.assertEqual((row[0],row[2]),(str(i+1),host))
                    ratio=speed[host]['A']['ns'][i]/v['ns'][i]
                    self.assertTrue(math.isfinite(ratio) and ratio>0)
                    self.assertEqual(ratio,v['speed'][i])
                    self.assertEqual(row[index],f'{ratio:.3f}×')
