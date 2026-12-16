"""Offline checks for the control contract. No Unity installation needed."""
import json
import unittest
from unittest.mock import Mock, patch
import p0
from pathlib import Path

import report
import upstream
from workdirs import scratch, work_directory
from freeze import ROOT, sha


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((ROOT/'reports/p0.json').read_text('utf8'))
        self.profiles = self.doc['profiles']

    def test_output_boundary(self):
        with scratch() as folder:
            root = Path(folder).resolve()
            with patch('workdirs.TEST_ROOT', root/'test'), patch.dict('os.environ'):
                self.assertEqual(work_directory(root/'test'/'run'), root/'test'/'run')
                with self.assertRaises(ValueError):
                    work_directory(root/'test'/'..'/'runtime')
                with self.assertRaises(ValueError):
                    work_directory(root/'test'/'source'/'out', root/'test'/'source')
                with self.assertRaises(ValueError):
                    work_directory(root.parent/'outside')
                with patch.object(Path, 'resolve', return_value=root/'elsewhere'):
                    with self.assertRaises(ValueError):
                        work_directory(root/'test')

    def test_reject_physical_system_volume(self):
        from pathlib import PureWindowsPath
        redirected = PureWindowsPath('C:/Users/example/xzlua/test')
        with patch('workdirs.TEST_ROOT',redirected), patch.object(Path,'resolve',return_value=redirected):
            with self.assertRaisesRegex(ValueError, 'non-C:'):
                work_directory(redirected)

    def test_extractor_sharing_violation(self):
        error=PermissionError()
        error.winerror=32
        log=Mock()
        with patch.object(p0.time,'sleep') as delay:
            log.replace.side_effect=[error,None]
            p0.archive_extractor_log(log)
            self.assertEqual(log.replace.call_count,2)
            delay.assert_called_once()
            log.replace.side_effect=PermissionError('access denied')
            with self.assertRaises(PermissionError):
                p0.archive_extractor_log(log)
            delay.assert_called_once()

    def test_retry_only_extractor_failures(self):
        for task in ('MovedFromExtractor', 'MovedFromExtractorCombine'):
            log = '## Script Compilation Error for: ' + task + ' Library/Bee/Assembly.dll.mvfrm'
            self.assertTrue(p0.extractor_failure(log))
            self.assertFalse(p0.extractor_failure(log+'\nerror CS1234'))
        self.assertFalse(p0.extractor_failure('## Script Compilation Error for: Csc file.cs'))

    def test_replay_observations(self):
        self.assertEqual(set(self.profiles), {'A','B','B1','C0','C1','C2'})
        self.assertEqual(report.files(report.FIXTURE), self.doc['inputs'])
        self.assertEqual(set(self.doc['locks']), {'xlua.json','zxlua.json'})
        for file,digest in self.doc['locks'].items():
            self.assertEqual(sha((ROOT/'baselines'/file).read_bytes()),digest)
        for profile, row in self.profiles.items():
            hosts = {'player'} if profile in ('C1','C2') else {'editor','player'}
            self.assertEqual(set(row['runs']),hosts)
            for host,result in row['runs'].items():
                self.assertEqual(report.observations(profile,host,result['raw']),result)

    def test_upstream_and_isolated_patch(self):
        upstream.verify()
        with scratch() as folder:
            target = Path(folder)/'Assets/XLua/Src/MethodWarpsCache.cs'
            target.parent.mkdir(parents=True)
            target.write_bytes((upstream.VENDOR/target.relative_to(folder)).read_bytes())
            p0.apply_control_patch(Path(folder))
            self.assertEqual(sha(target.read_bytes()),report.PATCHED)
            self.assertEqual(self.profiles['B1']['evidence']['patches'],
                             {report.PATCH.name:sha(report.PATCH.read_bytes())})

    def test_bad_logs(self):
        with scratch() as folder:
            path = Path(folder)/'editor.log'
            with self.assertRaises(FileNotFoundError):
                report.marker(path,'XZRESULT')
            for contents in ('', 'XZRESULT|{}\nXZRESULT|{}', 'XZRESULT|{}\nXZFAIL|error'):
                path.write_text(contents,encoding='utf8')
                with self.assertRaises(ValueError):
                    report.marker(path,'XZRESULT')

    def test_wrong_vm(self):
        stamp = self.profiles['C2']['evidence']['install']
        conf = '#define ZLUA_FAST_METATABLE 1'
        vm = '#define ZLUA_VM_INLINE_VEC 1\n#define ZLUA_VM_NATIVE_JIT 0'
        with self.assertRaisesRegex(ValueError,'NATIVE_JIT'):
            report.verify_flags('C2',stamp,conf,vm)
        with self.assertRaisesRegex(ValueError,'settings'):
            report.verify_flags('C1',stamp,conf,vm)

    def test_no_positive_control_no_zero_claim(self):
        r = self.profiles['A']['runs']['editor']['raw']
        r['positiveEvents']=0
        with self.assertRaisesRegex(ValueError,'control failed'):
            report.observations('A','editor',r)
        r['allocationEvents']=False
        with self.assertRaisesRegex(ValueError,'incorrect sample'):
            report.observations('A','editor',r)

    def test_changed_result_is_not_a_known_exception(self):
        r = self.profiles['B1']['runs']['player']['raw']
        for key,value in [('habRemaining',3), ('warmOverloads','12'), ('setCalls',2),
                          ('referenceDelta',1), ('close','failed'), ('warmMatchesCold',False)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                report.observations('B1','player',dict(r,**{key:value}))

    def test_reset_is_required_only_on_reference(self):
        r = self.profiles['C1']['runs']['player']['raw']
        with self.assertRaisesRegex(ValueError,'event.reset'):
            report.observations('C1','player',dict(r,resetAhbRemoves=-1))


if __name__ == '__main__':
    unittest.main()
