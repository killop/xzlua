"""The parity gate must fail on common omissions as well as single-host drift."""
import json
import unittest
from unittest.mock import patch

import parity
from freeze import ROOT, sha


class ParityTests(unittest.TestCase):
    def test_case_inventory(self):
        first = 'XZCASE|a|i:1|-'
        last = 'XZCASE|b|i:2|i:2'
        with patch.object(parity, 'SCHEMA', sha(b'a|False\nb|True')):
            rows = parity.read_cases(f'Unity\n{first}\n{last}\n')
            self.assertEqual(rows, {'a':('i:1','-'), 'b':('i:2','i:2')})
            for log in ('', first, f'{last}\n{first}', f'{first}\n{first}\n{last}',
                        f'{first}\n{last}|extra', f'{first}\nXZCASE|b|i:2|-'):
                with self.subTest(log=log), self.assertRaises(ValueError):
                    parity.read_cases(log)

    def test_observations_preserve_tags_and_signed_zero(self):
        for a,b in [('i:0','f:0000000000000000'), ('f:8000000000000000','f:0000000000000000'),
                    ('error:string:reject-call;1','error:string:reject-call;2')]:
            result = parity.differences({'D/editor':{'x':(a,'-')}, 'E2/player':{'x':(b,'-')}})
            self.assertEqual(result,[dict(host='E2/player',case='x',reason='D/editor',actual=b,expected=a)])

    def test_common_fault_and_warmup_drift(self):
        sample = {'initial.x':('i:0','-'), 'hot.x':('i:1','-'), 'ref.released':('1','0')}
        result = parity.differences({'D/editor':sample, 'E1/player':sample})
        self.assertEqual([r['reason'] for r in result],['before warmup','contract']*2)

    def test_execution_evidence(self):
        marker = parity.report.UNITY+'|False|True|1|4|100|7|8|9'
        self.assertEqual(parity.check_paths(marker,'E2','player')['compiledCalls'],100)
        for group,host,m in [('E2','editor',marker), ('E1','player',marker),
                             ('E2','player',marker.replace('True','False'))]:
            with self.assertRaises(ValueError):
                parity.check_paths(m,group,host)
        for field in range(4,9):
            fields = marker.split('|')
            fields[field] = '0'
            with self.subTest(counter=field), self.assertRaises(ValueError):
                parity.check_paths('|'.join(fields),'E2','player')

    def test_record_matches_automatic_packages(self):
        results = json.loads((ROOT/'reports/parity.json').read_text('utf8'))
        auto = json.loads((ROOT/'reports/automatic.json').read_text('utf8'))
        self.assertEqual(results['schema'],parity.SCHEMA)
        # The previous release predates the mixed-arity fixture. Recheck its
        # original inputs and compare the expanded suite in test_binding.py.
        original={k:sha(p.read_bytes()) for k,p in parity.FILES.items()
                  if k not in ('MixedOverloads.cs','BindingChecks.cs')}
        original['BindingChecks.cs']=sha((ROOT/'reports/binding/BindingChecks.v1.cs.txt').read_bytes())
        self.assertEqual(results['fixtures'],original)
        self.assertEqual(results['differences'],[])
        self.assertEqual(results['unity'],auto['unity'])
        self.assertEqual(set(results['profiles']),set(parity.CANDIDATES))
        self.assertEqual(results['hosts'],len(parity.CANDIDATES)*len(parity.HOSTS))
        digests = set()
        for group,record in results['profiles'].items():
            for key in ('plugin','package'):
                self.assertEqual(record[key],auto['profiles'][group][key])
            for host in parity.HOSTS:
                digests.add(record[host]['observations'])
        self.assertEqual(len(digests),1)
