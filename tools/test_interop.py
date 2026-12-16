"""Check that Tencent's two execution contexts cannot hide one another."""
import json
from workdirs import scratch
import unittest
from pathlib import Path
from unittest.mock import patch

import autobuild
import interop
from freeze import sha


class ExportTests(unittest.TestCase):
    def test_official_suite_matches_exports_and_benchmarks(self):
        reports = interop.ROOT/'reports'
        record = json.loads((reports/'interop.json').read_text('utf8'))
        exports = json.loads((reports/'validation.json').read_text('utf8'))['profiles']
        builds = json.loads((reports/'bench.json').read_text('utf8'))['stamps']
        self.assertEqual(record['upstream'], interop.upstream.SHA)
        self.assertEqual(record['cases'], interop.CASES)
        self.assertEqual(set(record['profiles']), set(interop.PROFILES))
        for name, row in record['profiles'].items():
            with self.subTest(profile=name):
                self.assertEqual(row['plugin'], builds[name]['dll'])
                for engine in ('editor', 'player'):
                    self.assertEqual(row[engine], dict(coroutine=273, main=273))
                if name != 'A':
                    self.assertEqual(row['package'], exports[name]['sha256'])
                    self.assertEqual(row['plugin'], exports[name]['plugin'])


class GeneratedBindingsTests(unittest.TestCase):
    def setUp(self):
        directory = scratch()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)
        self.gen = self.out/'project/Assets/XLua/Gen'
        self.gen.mkdir(parents=True)
        self.files = {'link.xml':b'<linker/>', 'XZSignatures.g.cs':b'// calls',
                      'DelegatesGensBridge.cs':b'// bridge', 'XLuaGenAutoRegister.cs':b'// registration'}
        self.log = self.out/'play.log'
        self.render()

    def render(self):
        plan = ''.join(name + ':' + sha(body).upper() + '\n' for name,body in sorted(self.files.items()))
        marker = 'XZLuaBindings_' + sha(plan.encode()).upper()
        for name,body in self.files.items():
            if name == 'XZSignatures.g.cs':
                body += ('\ninternal static class ' + marker + ' {}\n').encode()
            if name.endswith('.cs'):
                header = '// XZLua bindings ' + sha(body).upper()
            else:
                header = '<!-- XZLua Player bindings ' + sha(body).upper() + ' -->'
            (self.gen/name).write_bytes(header.encode() + b'\n' + body)
        self.log.write_text('finished! use 5 ms\nXZAUTO|4|4|0|' + marker + '\n' +
                            ('XZPLAY|True|True|' + marker + '\nXZRESULT|3|273|0|suspended\n') * 2,
                            encoding='utf8')

    def test_compiled_bindings_after_extractor_retry(self):
        _, marker = autobuild.generated(self.out,self.log)
        first = self.out/'build.extractor.log'
        final = self.out/'build.log'
        generation = f'XZAUTO|4|4|0|{marker}\n'
        done = f'XZAUTO|4|0|0|{marker}\nXZCOMPILED|{marker}\n'
        final.write_text(done,encoding='utf8')
        with self.assertRaisesRegex(ValueError,'one fresh generation'):
            autobuild.compiled_bindings(self.out)
        first.write_text(generation,encoding='utf8')
        with self.assertRaisesRegex(ValueError,'unexpected generation'):
            autobuild.compiled_bindings(self.out)
        first.write_text(generation+'## Script Compilation Error for: MovedFromExtractor lib',encoding='utf8')
        self.assertEqual(autobuild.compiled_bindings(self.out),(sorted(self.files),marker))
        for changed in (done.replace('|0|0|','|1|0|'), done.replace(marker,marker+'A',1)):
            final.write_text(changed,encoding='utf8')
            with self.assertRaisesRegex(ValueError,'changed on extractor retry'):
                autobuild.compiled_bindings(self.out)

    def test_invalid_body_and_editor_exclusion(self):
        self.assertEqual(autobuild.generated(self.out,self.log)[0], sorted(self.files))
        (self.gen/'link.xml').write_bytes((self.gen/'link.xml').read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'invalid link.xml'):
            autobuild.generated(self.out,self.log)
        self.files['DelegatesGensBridge.cs'] = b'#if !UNITY_EDITOR\n// bridge\n#endif'
        self.render()
        with self.assertRaisesRegex(ValueError, 'invalid shared output'):
            autobuild.generated(self.out,self.log)

    def test_repeat_play_requires_one_generation_and_same_bridge(self):
        with patch.object(interop, 'verify_runs', return_value=dict(main=273,coroutine=273)):
            entry = autobuild.play_results(self.out)
            self.assertEqual(entry['play'], entry['repeat'])
            log = self.log.read_text('utf8')
            for bad in [log + 'finished! use 5 ms\n', log.replace('True|True','True|False',1),
                        log.replace('XZPLAY|True|True|XZ', 'XZPLAY|True|True|oldXZ',1)]:
                self.log.write_text(bad, encoding='utf8')
                with self.assertRaises(ValueError):
                    autobuild.play_results(self.out)


class InteropTests(unittest.TestCase):
    def setUp(self):
        tmp = scratch()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        names = ['Suite.case' + str(i) for i in range(273)]
        for suffix in ('', '_co'):
            self.write('list' + suffix, '\n'.join(names))
            self.write('failed' + suffix, '')
        pin = patch.object(interop, 'CASES', sha('\n'.join(sorted(names)).encode()))
        pin.start()
        self.addCleanup(pin.stop)
        self.runlog = ('LUA: [==========] Running 273 tests from 3 test cases\n' +
                       ''.join(f'LUA: [       OK ] {name} (1 ms)\n' for name in names) +
                       'LUA: [  PASSED  ] 273 tests.\n')

    def write(self, name, text):
        (self.folder/('ltest_case_' + name + '.txt')).write_text(text, encoding='utf8')

    def test_both_runs(self):
        self.assertEqual(interop.verify_runs(self.runlog*2, self.folder), dict(main=273,coroutine=273))

    def test_coroutine_failure_despite_successful_main(self):
        self.write('failed_co', 'Suite.case4')
        with self.assertRaises(ValueError):
            interop.verify_runs(self.runlog*2, self.folder)

    def test_partial_and_substituted_runs(self):
        for log in (self.runlog, self.runlog*3,
                    self.runlog.replace('case1 ', 'case2 ') + self.runlog):
            with self.assertRaises(ValueError):
                interop.verify_runs(log, self.folder)

    def test_silent_list_change(self):
        self.write('list', 'Suite.case1')
        with self.assertRaises(ValueError):
            interop.verify_runs(self.runlog*2, self.folder)
